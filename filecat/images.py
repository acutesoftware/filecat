import re
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps


@dataclass(frozen=True)
class ImageSizes:
    initial: tuple[int, int] = (1024, 1024)
    describe: tuple[int, int] = (512, 512)
    thumbnail: tuple[int, int] = (128, 128)


def image_sizes(config):
    defaults = ImageSizes()

    def parse(key, default):
        value = config.get(key, f'{default[0]}x{default[1]}')
        match = re.fullmatch(r'([1-9][0-9]{0,3})[xX]([1-9][0-9]{0,3})', value) if isinstance(value, str) else None
        if not match:
            raise ValueError(f'{key} must be dimensions such as {default[0]}x{default[1]}')
        return int(match[1]), int(match[2])

    return ImageSizes(parse('IMAGE_SIZE_INITIAL', defaults.initial),
                      parse('IMAGE_SIZE_DESCRIBE', defaults.describe),
                      parse('IMAGE_SIZE_THUMBNAIL', defaults.thumbnail))


def resized_image(path, size, *, thumbnail=False):
    with Image.open(path) as source, BytesIO() as buffer:
        image = ImageOps.exif_transpose(source)
        image.thumbnail(size, Image.Resampling.LANCZOS)
        image = image.convert('RGB')
        if thumbnail:
            canvas = Image.new('RGB', size)
            canvas.paste(image, ((size[0] - image.width) // 2, (size[1] - image.height) // 2))
            canvas.save(buffer, format='PNG')
        else:
            image.save(buffer, format='JPEG', quality=85)
        return buffer.getvalue()
