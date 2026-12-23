// et_gemma4_passes: the prompt of a text task several times in one process, on ExecuTorch's own Gemma 4 runner, for the
// exports gemma4_e2e_runner runs (docs/executorch-arm-v1.md). passes.h has the options and the lines it adds.
//
// gemma4_e2e_runner (examples/models/gemma4/e2e_runner.cpp, v1.5.1) makes one pass and has no option for another. This
// file is its text path with a loop around Gemma4Runner::generate_text(), over the same unmodified runner sources,
// built by the same CMake project beside it (passes.cmake).
//
// Every pass is one generate_text() with the same configuration and its own Gemma4Stats, so all have one clock, the
// runner's own: the prompt from just before the model runs over it until its scores are there, the reply from the first
// picked token to the last. ET_PASS_END repeats the counts and times with three decimals; the report rounds to 10 ms
// from one second on.
//
// Nothing is carried over: generate_text() numbers the positions of its prompt from 0 and runs all of them, and the
// decoder cuts the cache to the positions up to the current one before it reads it (gemma4_attention.py
// _slice_cache_to_actual), all written by this pass. Gemma4Runner::reset() is not called because it does nothing here:
// it calls Module::load_method("text_decoder"), which returns at once for a method that is loaded (module.cpp).
#include <algorithm>
#include <cstdint>
#include <iostream>
#include <string>
#include <thread>

#include <gflags/gflags.h>

#include <executorch/examples/models/gemma4/runner/gemma4_runner.h>
#include <executorch/runtime/platform/log.h>

#if defined(ET_USE_THREADPOOL)
#include <executorch/extension/threadpool/cpuinfo_utils.h>
#include <executorch/extension/threadpool/threadpool.h>
#endif

#include "passes.h"

using executorch::examples::gemma4::Gemma4Runner;
using executorch::examples::gemma4::Gemma4Stats;
using executorch::examples::gemma4::GenerationConfig;

// gemma4_e2e_runner's options that the bench uses, with its defaults
DEFINE_string(model_path, "gemma4.pte", "Single PTE model path.");
DEFINE_string(tokenizer_path, "tokenizer.model", "Tokenizer model path.");
DEFINE_string(prompt, "", "Prompt for generation.");
DEFINE_int32(max_new_tokens, 100, "Maximum tokens to generate.");
DEFINE_double(temperature, 0.0, "Sampling temperature (0.0 = greedy).");
DEFINE_int32(cpu_threads, -1, "Number of CPU threads. -1 = auto-detect.");
DEFINE_bool(enable_workspace_sharing, true, "Enable XNNPACK PerModel workspace sharing + weight cache.");

int main(int argc, char** argv) {
  const double process_start = passes::now();
  gflags::ParseCommandLineFlags(&argc, &argv, true);
  std::string first_prompt;
  if (!passes::flags_ok() ||
      (!FLAGS_first_prompt_file.empty() && !passes::read_file(FLAGS_first_prompt_file, first_prompt))) {
    return 1;
  }
  if (FLAGS_prompt.empty()) {
    ET_LOG(Error, "et_gemma4_passes needs --prompt");
    return 1;
  }

#if defined(ET_USE_THREADPOOL)
  uint32_t threads = FLAGS_cpu_threads == -1 ? ::executorch::extension::cpuinfo::get_num_performant_cores()
                                             : static_cast<uint32_t>(FLAGS_cpu_threads);
  if (threads == 0) {
    threads = std::min(std::thread::hardware_concurrency(), 8u);
  }
  ET_LOG(Info, "Setting threadpool to %d threads", static_cast<int>(threads));
  ::executorch::extension::threadpool::get_threadpool()->_unsafe_reset_threadpool(threads);
#endif

  Gemma4Stats loaded;
  loaded.on_load_begin();
  Gemma4Runner runner(FLAGS_model_path, FLAGS_tokenizer_path, FLAGS_enable_workspace_sharing);
  const auto error = runner.load();
  ET_CHECK_MSG(error == executorch::runtime::Error::Ok, "Failed to load model");
  loaded.on_load_end();

  GenerationConfig config;
  config.max_new_tokens = FLAGS_max_new_tokens;
  config.temperature = static_cast<float>(FLAGS_temperature);

  for (int pass = 1; pass <= FLAGS_passes; ++pass) {
    passes::rest_before(pass);
    passes::begin(pass, process_start);
    Gemma4Stats stats = loaded; // the load's time and memory, everything else at zero
    double first_token = 0;
    auto token_callback = [&first_token](const std::string& token) {
      if (first_token == 0) {
        first_token = passes::now();
      }
      std::cout << token << std::flush;
    };
    const double started = passes::now();
    auto result = runner.generate_text(
        pass == 1 && !first_prompt.empty() ? first_prompt : FLAGS_prompt, config, token_callback, &stats);
    const double ended = passes::now();
    ET_CHECK_MSG(result.ok(), "Text generation failed");
    std::cout << std::endl;
    std::cerr << stats.report();
    passes::end(pass, started, first_token, ended,
                " prompt_tokens=" + std::to_string(stats.num_prompt_tokens) + " generated_tokens=" +
                    std::to_string(stats.num_generated_tokens) + " prefill_ms=" + passes::number(stats.prefill_ms) +
                    " generation_ms=" + passes::number(stats.generation_ms));
  }
  passes::all_done();
  return 0;
}
