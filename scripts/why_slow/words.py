"""An engine's operation or function name -> what it does, in words a reader who never opened that engine knows.

A name no rule knows goes to OTHER: the page then shows the name itself, so an unknown kernel is visible, not hidden.
"""
import functools
import re

MATMUL = "matrix multiplication"
WEIGHTS = "multiplying with the model's weights"
ATTENTION = "attention: multiplying queries, keys and values"
WAIT = "waiting for the other threads"
KERNEL = "the operating system (page faults, memory, waking threads)"
DRIVER = "the GPU driver"
PACK = "repacking matrices before they are multiplied"
SOFTMAX = "softmax"
COPY = "copying and clearing memory"
CONVERT = "converting number formats"
MATH = "element-wise math and norms"
MOVE = "slicing, gathering and reshaping tensors"
CACHE = "reading and writing the key-value cache"
SAMPLE = "choosing the next token"
TOKENS = "turning text into tokens"
ALLOC = "allocating memory"
TRANSFER = "moving data to and from the GPU"
YNN = "YNNPACK partitions (the engine does not time what is inside)"
OTHER = "everything else"

FUNCTION_RULES = [(re.compile(p, re.I), words) for p, words in (
    (r"^(thread_main|worker_thread|wait_\w+|spin_\w+|pthreadpool_(?!compute)\w*|ggml_barrier|ggml_graph_compute_(poll|check|kickoff)\w*|"
     r"ggml_thread_cpu_relax|\w*futex\w*|syscall|\w*pthread_cond_\w+|\w*pthread_mutex\w*|__psynch_\w+|__ulock_\w+|mach_msg\w*|"
     r"semaphore\w*|sched_yield|\w*nanosleep|__aarch64_(swp|ldadd|ldclr|ldset|cas)\w*|__wfe?|kevent\w*|poll|__ppoll|swtch_pri|"
     r"__workq_kernreturn|start_wqthread)$", WAIT),
    (r"^slinky::.*(wait_for|run_worker)$|^ggml_graph_compute_secondary_thread$", WAIT),
    (r"^\[kernel\]$", KERNEL),
    (r"flash_attn", ATTENTION),
    (r"sampler|top_?k|top_?p\b|argmax", SAMPLE),
    (r"sentencepiece|tokenizer|token_to_piece|bpe", TOKENS),
    (r"packw|_pack_|packx|repack|pack_lhs|pack_rhs|lhs_quant_pack|rhs_pack", PACK),
    (r"softmax|soft_max|raddstoreexpminusmax|f32_rmax", SOFTMAX),
    (r"gemm|gemv|mul_mat|vec_dot|matmul|sgemm|tinyblas|_dot_|::dot|\bdot\b|sdot|conv_?2d|igemm", MATMUL),
    (r"memmove|memcpy|memset|_copy|copy_|bzero|vec_cpy|forward_(dup|cpy|cont)", COPY),
    (r"vcvt|quantize|half::|fp16_to|fp32_to|to_float|from_float|convert", CONVERT),
    (r"malloc|calloc|\bfree\b|scudo|operator new|operator delete|je_|tcache|madvise|mmap", ALLOC),
    (r"slice|gather|select|\bpad\b|concat|reshape|transpose|get_rows|forward_(view|permute)|x32_|x8_", MOVE),
    (r"^ynn::\w+_(fp|bf|s|u|int)\d+|vadd|vmul|vsub|vdiv|vmax|vmin|vneg|vsqr|sqrt|sigmoid|gelu|silu|swish|tanh|_vec_|vec_|exp|sin\b|cos\b|rope|rms|norm|"
     r"rsum|rdsum|reduce|unary|binary|elementwise|clamp|raddexp|forward_(add|mul|div|sub|scale)", MATH),
)]
DRIVER_FILES = re.compile(r"libGLES|libOpenCL|libvulkan|vulkan\.|libgsl|libllvm-|libadreno|libEGL|AGXMetal|Metal$|IOGPU|libmali", re.I)

OPERATION_RULES = [(re.compile(p, re.I), words) for p, words in (
    (r"ynn", YNN),
    (r"batch matrix multiply|batched_mat_mul|sdpa|flash_attn|scaled_dot", ATTENTION),
    (r"fully.?connected|fc1x1|convolution|mul_mat|conv_2d", WEIGHTS),
    (r"soft_?max", SOFTMAX),
    (r"dynamic_update_slice|add_values_to_cache|kv_cache|update_cache|scatter", CACHE),
    (r"upload|download|bindtensorbuffer", TRANSFER),
    (r"topk|top_k|argmax", SAMPLE),
    (r"slice|gather|pad|concat|reshape|transpose|select|embedding_lookup|get_rows|\bcopy\b|\bcpy\b|cont\b|resize|tile|broadcast", MOVE),
    (r"convert|\bcast\b|quantize|dequant", CONVERT),
    (r"add|mul|sub|div|sigmoid|gelu|silu|tanh|norm|mean|reduce|sum|sqrt|square|sine|cosine|\bsin\b|\bcos\b|maximum|minimum|exp|rope|"
     r"logistic|reciprocal|negate|abs|glu|elementwise|clamp|min\b|max\b|less|greater|equal|logical", MATH),
)]


@functools.cache
def of_function(name, file):
    if DRIVER_FILES.search(file):
        return DRIVER
    for rule, words in FUNCTION_RULES:
        if rule.search(name):
            return words
    return OTHER


def of_operation(name):
    name = name.removeprefix("Delegate/")
    for rule, words in OPERATION_RULES:
        if rule.search(name):
            return words
    return OTHER


GGML_OP = re.compile(r"^ggml_compute_forward_(\w+)$")


def ggml_operation(frames, bare):
    """The operation of ggml's graph a stack belongs to (llama.cpp names one function per operation), or None."""
    for name, _ in reversed(frames):
        m = GGML_OP.match(bare(name))
        if m:
            return re.sub(r"_(one_chunk|f32|f16|q|i32|ext|any|bytes|same_cont|id)$", "", m.group(1))
    return None
