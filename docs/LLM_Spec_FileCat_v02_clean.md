## Current Status
The app works, but uses the entire daily allowance for Codex plan in about 19 minutes (only processed about 180 files).
Image classifications are good but the default is going to have to use local LLM's first.

## Changes Required

Please implement the changes below


### Change 01 - config should live with database

Create a new config file in the project root called config.py which contains ONLY the PROD_FOLDER location

PROD_FOLDER="D:\DATA_LLM\SAMPLE_DATA\filecat"

Move the config file "filecat.local.json" to the PROD_FOLDER location

The reason for this is to simplify setup and to allow multiple classifications.


Also, please update the config file local to have a more complete set of classifications instead of specific examples like wow_screenshots and hamburgers.  
The default classifiers can pretty much be 'photos', 'screenshots', 'medical', 'docs', 'misc'

Remember we are not just classifying images - the purpose of this is to classifer ANY set of files.


### Change 02 - implement local LLM as default

Check the local Ollama install as the first instance and have a unit test that can make sure this app can access the local LLM - eg "llama3.2-vision".

Add a configuration setting for this local model and 2 others - "llama2-uncensored" and "qwen3-v1:8b"
This means there are 4 LLMs to choose from - the 3 local ones and ChatGPT 

Change the default setting for image classification to use the local LLM above


### Change 03 - documentation

Please add the following documentation to / docs /

#### filecat_admin.md
describes what needs to be done to do a fresh install

It needs to cover HOW the database is generated.

#### filecat_user_guide.md
describes how to RUN the app, this should be simple but cover all the steps. It should refer to steps in filecat_admin.md when needed.

This includes adding the paths

Adding categories
This should include how to search the database

All the command line switches and BAT files
