Instead of sending full size images to the LLM we should resize them first.

Also, we want to keep a thumbnail view in the database

The parameters should be saved in the json config

## change v03_01 - resize image for initial classification

when sending an image, resize it to IMAGE_SIZE_INITIAL=1024x1024
and include that param in the json file

There should be a 'HAS_TEXT' classifier on that image == Y/N which will allow for future classicaitons


## change v03_02 - describe the image

resize the image again to IMAGE_SIZE_DESCRIBE=512x512 and use this to send to LLM to describe the image


## change v03_03 - save this image to the database

resize the image to 128x128 and save it as blob to database in the files table - SQLite should be able to view the image

Also, update the view u_file_tag to include the image
