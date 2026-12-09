import re
import warnings
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps


@dataclass(frozen=True)
class ImageSizes:
    initial: tuple[int, int] = (1024, 1024)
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
                      parse('IMAGE_SIZE_THUMBNAIL', defaults.thumbnail))


PREVIEW_DIRECTORY = Path('previews', 'llm')
MANAGED_PREVIEW = re.compile(r'[1-9][0-9]*-[1-9][0-9]*\.jpg')


def preview_path(folder, relative):
    prefix = PREVIEW_DIRECTORY.as_posix() + '/'
    if (not isinstance(relative, str) or not relative.startswith(prefix)
            or not MANAGED_PREVIEW.fullmatch(relative.removeprefix(prefix))):
        raise ValueError('Invalid image preview path')
    parent = Path(folder).resolve()
    path = parent / relative
    if path.resolve() != path:
        raise ValueError('Image preview path points outside its managed location')
    return path


def preview_name(file_id, revision):
    return (PREVIEW_DIRECTORY / f'{file_id}-{revision}.jpg').as_posix()


def stored_preview(job, folder, bounds=None):
    if (job.get('llm_preview_revision') != job['file_revision']
            or job.get('llm_preview_path') != preview_name(job['file_id'], job['file_revision'])
            or (bounds is not None and bounds != (job.get('llm_preview_width'), job.get('llm_preview_height')))):
        raise ValueError('Image preview is unavailable for this file revision')
    return preview_path(folder, job['llm_preview_path'])


def image_assets(path, thumbnail_size=None, preview_size=None):
    """Decode once and derive the requested PNG and JPEG (quality 85)."""
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source)
            rgba = image.convert('RGBA')
    background = Image.new('RGBA', rgba.size, (224, 224, 224, 255))
    background.alpha_composite(rgba)
    rgb = background.convert('RGB')
    thumb = preview = None
    if thumbnail_size:
        small = rgb.copy()
        small.thumbnail(thumbnail_size, Image.Resampling.LANCZOS)
        canvas = Image.new('RGB', thumbnail_size)
        canvas.paste(small, ((canvas.width - small.width) // 2, (canvas.height - small.height) // 2))
        with BytesIO() as buffer:
            canvas.save(buffer, format='PNG')
            thumb = buffer.getvalue()
    if preview_size:
        rgb.thumbnail(preview_size, Image.Resampling.LANCZOS)
        with BytesIO() as buffer:
            rgb.save(buffer, format='JPEG', quality=85)
            preview = buffer.getvalue()
    return thumb, preview
