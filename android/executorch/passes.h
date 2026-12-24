// What et_llama_passes and et_gemma4_passes share: several passes of one prompt in one process.
//
//   --passes N --rest S          the same prompt N times on the loaded model, S seconds of sleep before every
//                                pass after the first. Default 1 and 0: then nothing below is printed and the
//                                output is the maker's program's, line for line.
//   --first_prompt_file <path>   a diagnostic (--passes only): pass 1 runs this text instead. A later pass
//                                that writes what a fresh process writes shows that nothing of pass 1 is left.
//
// With --passes N > 1, on stdout and on stderr alike, so that each stream can be cut into its passes:
//   ET_PASS pass=<k> passes=<N> rest_s=<S> process_started_at=<t>    before a pass, after its rest
//   ET_PASS_END pass=<k> started_at=<t> first_token_at=<t> ended_at=<t> [<name>=<value> ...]
//   ET_PASSES_END passes=<N>                                          none is missing
// Times are seconds since 1970 by the system clock.
#pragma once

#include <chrono>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <thread>

#include <gflags/gflags.h>

DEFINE_int32(passes, 1, "How many times the prompt runs in this process.");
DEFINE_int32(rest, 0, "Seconds of sleep before every pass after the first.");
DEFINE_string(first_prompt_file, "", "Diagnostic: pass 1 runs this text instead of the prompt.");

namespace passes {

inline double now() {
  return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}

inline bool several() {
  return FLAGS_passes > 1;
}

// false = a bad combination of flags, said on stderr.
inline bool flags_ok() {
  if (FLAGS_passes < 1 || FLAGS_rest < 0 || (!several() && (FLAGS_rest > 0 || !FLAGS_first_prompt_file.empty()))) {
    std::fprintf(stderr, "--passes needs 1 or more, --rest 0 or more; --rest and --first_prompt_file need --passes 2 or more\n");
    return false;
  }
  return true;
}

inline bool read_file(const std::string& path, std::string& out) {
  std::ifstream file(path, std::ios::in | std::ios::binary);
  if (!file) {
    std::fprintf(stderr, "cannot read %s\n", path.c_str());
    return false;
  }
  out.assign(std::istreambuf_iterator<char>(file), std::istreambuf_iterator<char>());
  return true;
}

inline void say(const std::string& line) {
  std::cout << std::flush; // the maker's Gemma 4 program streams through cout, the other one through printf
  for (FILE* stream : {stdout, stderr}) {
    std::fprintf(stream, "%s\n", line.c_str());
    std::fflush(stream);
  }
}

inline std::string number(double value) {
  char text[64];
  std::snprintf(text, sizeof(text), "%.3f", value);
  return text;
}

inline void rest_before(int pass) {
  if (pass > 1 && FLAGS_rest > 0) {
    std::this_thread::sleep_for(std::chrono::seconds(FLAGS_rest));
  }
}

inline void begin(int pass, double process_start) {
  if (several()) {
    say("ET_PASS pass=" + std::to_string(pass) + " passes=" + std::to_string(FLAGS_passes) +
        " rest_s=" + std::to_string(pass > 1 ? FLAGS_rest : 0) + " process_started_at=" + number(process_start));
  }
}

inline void end(int pass, double started, double first_token, double ended, const std::string& more = "") {
  if (several()) {
    say("ET_PASS_END pass=" + std::to_string(pass) + " started_at=" + number(started) +
        " first_token_at=" + number(first_token) + " ended_at=" + number(ended) + more);
  }
}

inline void all_done() {
  if (several()) {
    say("ET_PASSES_END passes=" + std::to_string(FLAGS_passes));
  }
}

} // namespace passes
