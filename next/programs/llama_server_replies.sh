#!/system/bin/sh
# Ask a llama-server one question several times in one start and print each answer: llama_server_replies.py for the shell of a phone.
#
#     sh llama_server_replies.sh SERVER --prompt-file FILE --tokens N --replies N [--rest SECONDS] [--thinking true|false] WORDS FOR THE SERVER
#
# Every answer stands behind a line "<<< reply N >>>", as the one line of JSON that the server gives, with its timings.
#
# No question finds anything of an earlier one: the server gets one slot and no prompt cache, each request says cache_prompt false,
# and an answer for which the server took a token from a cache is not printed.
#
# The server takes the place of this script, so that its memory and its exit code are the ones that others see. A part of the script
# stays beside it, asks the questions and ends it.
# Only what a phone has: sh, and toybox for the rest. Its nc must not come to the end of its input, because the server takes a client
# that stops sending for one that has left. So it reads from a pipe that this script holds open; the pipe has no name, because a phone
# may refuse to make one that has.

SERVER=$1
shift
FILE= TOKENS=128 REPLIES=1 REST=0 THINKING= take=
for word; do  # this script's own words, wherever they stand. Every other one is the server's
  shift
  case $take in
    --prompt-file) FILE=$word ;;
    --tokens) TOKENS=$word ;;
    --replies) REPLIES=$word ;;
    --rest) REST=$word ;;
    --thinking) THINKING=",\"chat_template_kwargs\":{\"enable_thinking\":$word}" ;;
    *) case $word in --prompt-file | --tokens | --replies | --rest | --thinking) ;; *) set -- "$@" "$word" ;; esac ;;
  esac
  case $take$word in --prompt-file | --tokens | --replies | --rest | --thinking) take=$word ;; *) take= ;; esac
done
[ -r "$FILE" ] || { echo "no prompt file $FILE" >&2; exit 2; }
LIBS=$LD_LIBRARY_PATH
unset LD_LIBRARY_PATH  # the engine's folder is for the engine alone
PORT=$((20000 + $$ % 12000))  # below the ones that a system gives out by itself

# A question with the text of the prompt as a word of JSON. Its last line has no end where the file has none. The text is never a word of
# a command: a program takes no more than 128 KB in one, and printf is a program where the shell has none of its own.
TAB=$(printf '\t') CR=$(printf '\r') NL='
'
[ -n "$(tail -c 1 "$FILE")" ] && last='$!' || last=
question() {
  printf '{"messages":[{"role":"user","content":"'
  sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e "s/$TAB/\\\\t/g" -e "s/$CR/\\\\r/g" -e "$last"'s/$/\\n/' "$FILE" | tr -d '\n'
  printf '"}],"max_tokens":%s,"temperature":0,"cache_prompt":false,"stream":false%s}' "$TOKENS" "$THINKING"
}
SIZE=$(($(question | wc -c)))

# $$ is the server, once it has taken this script's place. One that has ended can stay in the list of processes as a Z for a while.
there() { read -r _ _ state _ 2>/dev/null </proc/$$/stat && [ "$state" != Z ]; }

leave() {  # the server ends well. With a reason it does not, so that nobody takes the launch for a good one
  [ -z "$1" ] || { echo "$1" >&2; kill -9 $$ 2>/dev/null; exit; }
  kill $$ 2>/dev/null
  n=0
  while there && [ $n -lt 50 ]; do sleep 0.2 2>/dev/null || sleep 1 || break; n=$((n + 1)); done
  kill -9 $$ 2>/dev/null
  exit
}

send() {  # the first line of a request, the size of its body and what writes that; gives the whole answer
  : | {
    exec 3<>/proc/self/fd/0 4>/proc/self/fd/0 </dev/null
    (
      exec >&4 2>/dev/null 3>&- 4>&-  # it can only write, so it ends when nobody reads any more. Behind ")" a shell would keep the old ones too
      printf '%s HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: %s\r\nConnection: close\r\n\r\n' "$1" "$2"
      $3
    ) &
    exec 4>&-
    nc 127.0.0.1 "$PORT" <&3 2>/dev/null
    exec 3>&-
  }
}

ask() {
  # Looked at once and first: a shell that cannot redirect its own numbers ends without a word, and the wait below would never end.
  : | (exec 3<>/proc/self/fd/0 4>/proc/self/fd/0) 2>/dev/null || leave "no pipe can be held open here"
  until case $(send "GET /health" 0 true) in "HTTP/1."?" 200"*) true ;; *) false ;; esac; do
    there || exit
    sleep 0.1 2>/dev/null || sleep 1 || leave "cannot wait for the server"
  done
  k=0
  while [ $k -lt "$REPLIES" ]; do
    [ "$k" = 0 ] || [ "$REST" = 0 ] || sleep "$REST" || leave "invalid rest"
    k=$((k + 1))
    answer=$(send "POST /v1/chat/completions" "$SIZE" question)
    case $answer in "HTTP/1."?" 200"*) ;; *) leave "reply $k was refused: ${answer%%"$CR"*} ${answer##*"$NL"}" ;; esac
    answer=${answer#*"$CR$NL$CR$NL"}
    case $answer in *'"cache_n":0,'*) ;; *) leave "the server took tokens of reply $k from a cache" ;; esac
    # A reply can exceed the limit of one argument to an external printf.
    cat <<EOF
<<< reply $k >>>
$answer
EOF
  done
  leave
}

ask &
[ -z "$LIBS" ] || export LD_LIBRARY_PATH="$LIBS"
exec "$SERVER" --host 127.0.0.1 --port "$PORT" --offline -np 1 --no-cache-prompt --cache-ram 0 --ctx-checkpoints 0 --no-context-shift \
  --jinja --reasoning-format none "$@" </dev/null >&2
