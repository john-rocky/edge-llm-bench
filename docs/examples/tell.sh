#!/bin/sh
# An example for the setting "tell". Copy this file into the folder of your cloud-week.json and write "tell": "sh tell.sh".
# It is called with the path of a short text when a number changed or may have changed, or when a run did not end well, and
# adds the text to a file. On GitHub that file is gone after the job: there, put the command of your mail or chat here.
# Its address belongs in a variable (in the workflow: the secret TELL_TO), not in a file of your repository.
{ date -u '+%Y-%m-%d %H:%M UTC'; cat "$1"; echo; } >> cloud-week-news.txt
