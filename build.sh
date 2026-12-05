#!/usr/bin/env bash
# Exit on error
set -o errexit

# Install dependencies
pip install -r requirements.txt

#Required for parser api
python -m spacy download en_core_web_sm
python -m nltk.downloader words
python -m nltk.downloader stopwords