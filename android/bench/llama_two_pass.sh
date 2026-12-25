#!/system/bin/sh
# llama_two_pass.sh: one llama.cpp text task, two full passes in one engine process (same-state-rule,
# methodology/fairness-rules.md).
#
#   sh <folder>/llama_two_pass.sh [--passes=<n>] <request> <rest_s> <limit_s> <server_dir> <llama-server flags...>
#
# --passes     more than two passes, for a trial: the second one still counts (run_cell.PASSES)
# <request>    the whole HTTP request, headers and body (parsers.llama_server_http, made on the host, pushed beside the prompt)
# <rest_s>     seconds of rest before every pass but the first
# <limit_s>    the longest wait for each pass, and for the start where it is below $START
# <server_dir> the folder that holds llama-server (its name is appended here, so that `pgrep -f llama-server`, which the
#              launch's memory sampler uses, matches the engine and never this script)
#
# llama-cli cannot make a second pass: its second turn reads the text from the prompt cache, and the switch that turns the
# cache off exists for the server alone. llama-cli itself starts the same server code in its own process and sends it this
# same request over 127.0.0.1, so the engine does the same work in both.
#
# Only what every phone has: sh (mksh) and toybox. The request goes through `nc` as a co-process, because nc closes its
# sending side when its input ends, and llama-server takes that for a client that left and stops generating.
#
# Prints, for parsers.parse_llama_two_pass (times are $EPOCHREALTIME):
#   ===TWO_PASS launch <t>===
#   ===TWO_PASS ready <t>===
#   ===TWO_PASS pass <n> start <t>===
#   ===TWO_PASS pass 1 word <t>===         the first visible text of the first answer has come (to 20 ms)
#   ===TWO_PASS pass <n> end <t>===
#   ===TWO_PASS answer <n>===, then the server's answer as it came
#   ===TWO_PASS server log===, then the server's log
#   ===TWO_PASS stopped <the server's exit code> <ok | why it failed>===
# Exit code 0 = both answers complete and the server gone; 1 = it failed, the last line says how; 143 = ended by a signal.

PASSES=2
case $1 in --passes=*) PASSES=${1#*=}; shift ;; esac
REQUEST=$1 REST=$2 LIMIT=$3 SERVER=$4/llama-server
shift 4
LIBS=$LD_LIBRARY_PATH
unset LD_LIBRARY_PATH  # the engine's folder is for the engine: the phone's own tools do not search it
# what it writes lies beside it, wherever it is started from: the current folder is the engine's, whose files are pinned
HERE=${0%/*}
[ "$HERE" != "$0" ] || HERE=.
# Each launch has files of its own: a launch whose time ran out may still sleep here when the next one works
OUT=$HERE/two_pass_$$
LOG=${OUT}_server.log
SERVER_PID= CLIENT_PID= REST_PID= WHY="the script stopped before its end"

# TERM first (the server ends its device sessions), KILL after $TICKS x 0.2 s: 10 s, and 1 s when this script itself was told to
# end, because `timeout -k 2` kills it 2 s later and the server would stay
TICKS=50
stop_server() {
  [ -n "$SERVER_PID" ] || return
  kill "$SERVER_PID" 2>/dev/null
  n=0
  while kill -0 "$SERVER_PID" 2>/dev/null && [ $n -lt $TICKS ]; do
    sleep 0.2
    n=$((n + 1))
  done
  kill -9 "$SERVER_PID" 2>/dev/null
  wait "$SERVER_PID" 2>/dev/null
  SERVER_RC=$?
  SERVER_PID=
}

# Every way out comes through here: the end, a failure, and the time limit's TERM.
finish() {
  trap '' HUP INT TERM
  [ -n "$REST_PID" ] && kill "$REST_PID" 2>/dev/null
  [ -n "$CLIENT_PID" ] && kill "$CLIENT_PID" 2>/dev/null
  SERVER_RC=-
  stop_server
  n=0
  while [ $n -lt "$PASSES" ]; do
    n=$((n + 1))
    [ -f "${OUT}_$n.out" ] || continue
    echo "===TWO_PASS answer $n==="
    cat "${OUT}_$n.out"
    echo
    rm -f "${OUT}_$n.out"
  done
  echo "===TWO_PASS server log==="
  cat $LOG
  rm -f $LOG
  echo
  echo "===TWO_PASS stopped $SERVER_RC $WHY==="
  trap - EXIT
  exit "$1"
}
trap 'WHY="ended by a signal" TICKS=5; finish 143' HUP INT TERM
trap 'finish 1' EXIT

fail() {
  WHY=$1
  finish 1
}

# Watches the first answer until it holds a visible character, the model's thinking included. Only builtins: no process is
# started while the engine works. The read from descriptor 6 never gets a line; it is the pause between two looks.
first_word() {
  LINE= ALIVE=1
  until [ -r "${OUT}_1.out" ]; do IFS= read -r -t 0.02 l <&6 2>/dev/null; done
  exec 5<"${OUT}_1.out"
  while [ -n "$ALIVE" ]; do
    kill -0 $CLIENT_PID 2>/dev/null || ALIVE=
    while IFS= read -r l <&5; do
      LINE=$LINE$l
      case $LINE in
        *'content":"'*)
          TEXT=${LINE#*'content":"'}
          TEXT=${TEXT%%'"'*}
          while :; do
            case $TEXT in
              ' '*) TEXT=${TEXT#' '} ;;
              '\n'* | '\t'* | '\r'*) TEXT=${TEXT#??} ;;
              *) break ;;
            esac
          done
          if [ -n "$TEXT" ]; then
            echo "===TWO_PASS pass 1 word $EPOCHREALTIME==="
            exec 5<&-
            return
          fi
          ;;
      esac
      LINE=
    done
    LINE=$LINE$l  # a line still being written
    [ $((SECONDS - T0)) -lt "$LIMIT" ] || break
    [ -n "$ALIVE" ] && IFS= read -r -t 0.02 l <&6 2>/dev/null
  done
  exec 5<&-
}

n=0
for f in "$HERE"/two_pass_*; do  # what a script left that was killed before it could tidy up
  n=${f##*/two_pass_}
  n=${n%%_*}
  case $n in '' | *[!0-9]*) ;; *) kill -0 "$n" 2>/dev/null || rm -f "$f" ;; esac
done
[ -r "$REQUEST" ] || fail "no request file $REQUEST"
echo "===TWO_PASS launch $EPOCHREALTIME==="
# port 0: the system picks a free one and the server's log names it, so an answer can only come from this server
if [ -n "$LIBS" ]; then
  LD_LIBRARY_PATH=$LIBS "$SERVER" "$@" --host 127.0.0.1 --port 0 >$LOG 2>&1 </dev/null &
else
  "$SERVER" "$@" --host 127.0.0.1 --port 0 >$LOG 2>&1 </dev/null &
fi
SERVER_PID=$!

# The server says "listening on" after the model is loaded and its own warm-up run has ended. b13368 names its address there,
# b13642 says localhost where that name leads to it. A build that says something else is told apart from a slow start: at once
# when it names another address, and after $START s, far longer than a model takes to load, when the line does not come at all.
START=300
[ "$START" -lt "$LIMIT" ] || START=$LIMIT
PORT= LINE= T0=$SECONDS
until [ -r $LOG ]; do sleep 0.1; done
exec 4<$LOG
while [ -z "$PORT" ]; do
  while IFS= read -r l <&4; do
    LINE=$LINE$l
    case $LINE in
      *"listening on http://127.0.0.1:"[0-9]* | *"listening on http://localhost:"[0-9]*)
        PORT=${LINE##*"listening on http://"}
        PORT=${PORT#*:}
        PORT=${PORT%%[!0-9]*}
        READY=$EPOCHREALTIME
        break
        ;;
      *": listening on "*) fail "the server gives an address that this script does not know: ${LINE##*": listening on "}" ;;
    esac
    LINE=
  done
  [ -n "$PORT" ] && break
  LINE=$LINE$l  # a line still being written
  kill -0 $SERVER_PID 2>/dev/null || fail "the server ended before it was ready"
  [ $((SECONDS - T0)) -lt "$START" ] || fail "the server did not say where it listens within $START s"
  sleep 0.1
done
exec 4<&-
echo "===TWO_PASS ready $READY==="

n=0
while [ $n -lt "$PASSES" ]; do
  n=$((n + 1))
  if [ $n != 1 ] && [ "$REST" != 0 ]; then
    sleep "$REST" &
    REST_PID=$!
    wait $REST_PID
    REST_PID=
    kill -0 $SERVER_PID 2>/dev/null || fail "the server ended between the passes"
  fi
  echo "===TWO_PASS pass $n start $EPOCHREALTIME==="
  # The answer goes to a file. Descriptor 3 keeps the co-process pipe open as long as nc lives and nothing is written to it, so
  # the read below sleeps through the pass: it wakes when nc or the server ends, or at the limit. The pipe is read from
  # descriptor 6, not by `read -p`: when such a read runs out of time the shell closes the pipe, and every later one comes back
  # at once, a loop without a pause on the engine's own cores.
  nc 127.0.0.1 "$PORT" 3>&1 >"${OUT}_$n.out" 2>/dev/null |&
  CLIENT_PID=$!
  exec 6<&p
  cat "$REQUEST" >&p || fail "pass $n: the request could not be sent"
  T0=$SECONDS
  [ $n = 1 ] && first_word
  while kill -0 $CLIENT_PID 2>/dev/null; do
    LEFT=$((LIMIT - SECONDS + T0))
    [ $LEFT -gt 0 ] || fail "pass $n was not complete after $LIMIT s"
    IFS= read -r -t $LEFT l <&6 2>/dev/null
  done
  END=$EPOCHREALTIME
  exec 6<&-
  wait $CLIENT_PID
  CLIENT_PID=
  echo "===TWO_PASS pass $n end $END==="
  # an answer that breaks off: a server that ends closes its connection a moment before it is gone
  case $(tail -c 64 "${OUT}_$n.out" 2>/dev/null) in *"[DONE]"*) ;; *) sleep 0.5 ;; esac
  kill -0 $SERVER_PID 2>/dev/null || fail "the server ended in pass $n"
  HEAD=
  IFS= read -r HEAD <"${OUT}_$n.out"
  case $HEAD in
    "HTTP/1.1 200"*) ;;
    *) fail "pass $n was refused: ${HEAD%?}" ;;
  esac
done
WHY=ok
finish 0
