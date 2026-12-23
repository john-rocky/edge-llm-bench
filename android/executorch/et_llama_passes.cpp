// et_llama_passes: the prompt of a text task several times in one process, on ExecuTorch's own text runner, for the
// Qwen 3 exports llama_main runs (docs/executorch-arm-v1.md). passes.h has the options and the lines it adds.
//
// llama_main (examples/models/llama/main.cpp, v1.5.1) can run a full pass before the timed one (--warmup), but it
// prints no numbers of that pass, and it cannot rest in between: TextLLMRunner::warmup ends with reset(), and
// generate() starts its clock in its first lines. This file is llama_main's main() with a loop around generate(), over
// the same unmodified library, built by the maker's CMake project beside llama_main (passes.cmake).
//
// Every pass is one TextLLMRunner::generate() with the same configuration, so all have one clock, the library's own:
// it starts before the prompt is encoded, stops the prompt at the first output token, and is printed as the
// "PyTorchObserver {...}" line. Before every later pass comes reset(), what warmup() itself calls: position 0, no
// token kept, the counters at zero. The prompt is then prefilled whole from position 0; the library's log says so for
// each pass ("Max new tokens resolved: ..., given pos_ P, num_prompt_tokens P": as many positions filled as the prompt
// has tokens). The cache's memory is not cleared, but a step reads only the positions this pass has written.
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

#include <gflags/gflags.h>

#include <executorch/examples/models/llama/runner/runner.h>

#if defined(ET_USE_THREADPOOL)
#include <executorch/extension/threadpool/cpuinfo_utils.h>
#include <executorch/extension/threadpool/threadpool.h>
#endif

#include "passes.h"

// llama_main's options that the bench uses, with its defaults
DEFINE_string(model_path, "llama2.pte", "Model serialized in flatbuffer format.");
DEFINE_string(tokenizer_path, "tokenizer.bin", "Tokenizer stuff.");
DEFINE_string(prompt_file, "", "Path to a file containing the prompt.");
DEFINE_double(temperature, 0.8f, "Temperature; 0 = greedy argmax sampling (deterministic).");
DEFINE_int32(max_new_tokens, -1, "Total number of tokens to generate, excluding the prompt.");
DEFINE_int32(cpu_threads, -1, "Number of CPU threads. -1 = the library's count of performant cores.");

namespace llm = ::executorch::extension::llm;

int main(int argc, char** argv) {
  const double process_start = passes::now();
  gflags::ParseCommandLineFlags(&argc, &argv, true);
  std::string prompt, first_prompt;
  if (!passes::flags_ok() || !passes::read_file(FLAGS_prompt_file, prompt) ||
      (!FLAGS_first_prompt_file.empty() && !passes::read_file(FLAGS_first_prompt_file, first_prompt))) {
    return 1;
  }
  if (FLAGS_max_new_tokens < 1) {
    ET_LOG(Error, "et_llama_passes needs --max_new_tokens >= 1");
    return 1;
  }
  const float temperature = static_cast<float>(FLAGS_temperature);

#if defined(ET_USE_THREADPOOL)
  const uint32_t threads = FLAGS_cpu_threads == -1 ? ::executorch::extension::cpuinfo::get_num_performant_cores()
                                                   : static_cast<uint32_t>(FLAGS_cpu_threads);
  ET_LOG(Info, "Resetting threadpool with num threads = %d", static_cast<int>(threads));
  if (threads > 0) {
    ::executorch::extension::threadpool::get_threadpool()->_unsafe_reset_threadpool(threads);
  }
#endif

  std::unique_ptr<llm::TextLLMRunner> runner = example::create_llama_runner(
      FLAGS_model_path, FLAGS_tokenizer_path, std::vector<std::string>(), temperature, nullptr, "forward");
  if (runner == nullptr) {
    ET_LOG(Error, "Failed to create llama runner");
    return 1;
  }
  llm::GenerationConfig config{};
  config.temperature = temperature;
  config.max_new_tokens = FLAGS_max_new_tokens;

  for (int pass = 1; pass <= FLAGS_passes; ++pass) {
    passes::rest_before(pass);
    if (pass > 1) {
      runner->reset();
    }
    passes::begin(pass, process_start);
    double started = 0, first_token = 0, ended = 0;
    // the callback runs after the last clock read of the pass
    const auto error = runner->generate(
        pass == 1 && !first_prompt.empty() ? first_prompt : prompt, config, {}, [&](const llm::Stats& stats) {
          started = stats.inference_start_ms / 1000.0;
          first_token = stats.first_token_ms / 1000.0;
          ended = stats.inference_end_ms / 1000.0;
        });
    if (error != ::executorch::runtime::Error::Ok) {
      ET_LOG(Error, "Failed to run llama runner, pass %d", pass);
      return 1;
    }
    passes::end(pass, started, first_token, ended);
  }
  passes::all_done();
  return 0;
}
