"""What may not go out with a record. The same as in scripts/session_check.py and scripts/dashboard_post.py (test_night.py compares them)."""
import re

# the largest file ever committed under results/raw is 4,961,673 bytes (git ls-tree, 2026-10-18)
BIG_FILE_BYTES = 5_000_000
# model weights and raw traces (.gitignore "Models and weights — never commit"; 7362040, f3db1b2),
# and engine binaries (.gitignore android/bin/: build output; no executable or library has ever
# been committed under results/raw)
WEIGHT_TRACE_EXT = (".litertlm", ".gguf", ".pte", ".onnx", ".onnx.data", ".safetensors", ".bin",
                    ".tflite", ".task", ".mlpackage", ".mlmodelc", ".mlmodel", ".aimodel",
                    ".perfetto-trace", ".trace", ".perf.data", ".xnnpack_cache",
                    ".so", ".dylib", ".a", ".apk", ".aar", ".ipa")
BINARY_MAGIC = (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
# credentials
SECRET_RES = [
    ("anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("anthropic key variable", re.compile(r"ANTHROPIC_API_KEY\s*[=:]\s*[\"']?[A-Za-z0-9_-]{8,}")),
    ("hugging face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("github token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("aws key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("google oauth token", re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}")),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}")),
]

def name_forms(user):
    """(pattern, replacement) for the account name in each form session_check.py's user-name
    rule reads."""
    u = re.escape(user)
    return [(re.compile("/Users/" + u), "/Users/USER"), (re.compile("/home/" + u), "/home/USER"),
            (re.compile("-Users-" + u + "-"), "-Users-USER-"), (re.compile("_bazel_" + u), "_bazel_USER"),
            (re.compile(r"(?<![A-Za-z0-9])" + u + r"(\s+)(staff|wheel|admin)\b"), r"USER\1\2")]


def device_forms():
    """(pattern, replacement) for this host's device ids (scripts/device_ids.py): an adb serial -> <serial>, an
    Apple UDID or CoreDevice id -> <device-id>; a committed record names the phone by its model only."""
    import device_ids
    return [(re.compile(re.escape(v)), r) for v, r in
            sorted(device_ids.placeholders().items(), key=lambda x: -len(x[0]))]


def app_forms():
    """(pattern, replacement) for the ids of our own apps: com.<who built it>.llmbench -> com.USER.llmbench, the form the
    stored logs have. No program reads the id from a log."""
    return [(re.compile(r"\bcom\.(?!(?:USER|example)\.)[A-Za-z0-9_-]+(?=\.(?:llmbench|asrbench|litertbenchmark)\b)"), "com.USER")]


# a system service's log line can end in a short link that opens for nobody outside the vendor; only in a phone's logcat,
# where no record is read from it (a reply or a record may hold the same letters)
LOGCAT_FORMS = [(re.compile(r"(?<![\w/.:-])(?:https?://)?go/[\w./-]*\w"), "<link>")]
