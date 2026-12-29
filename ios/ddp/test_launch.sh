#!/usr/bin/env bash
# The app's harness (SourcesDDP/DDPHarness.swift) with stand-ins for the engine: what one launch leaves in Documents/out/,
# with its words from the arguments file and from the environment (DDPLaunch.swift). Needs a Swift compiler, on a Mac or
# on Linux, and no phone. SWIFTC names another compiler.
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd)
swiftc=${SWIFTC:-swiftc}
command -v "$swiftc" >/dev/null || { echo "test_launch: skipped, no Swift compiler here (SWIFTC names one)"; exit 0; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"

cat > Engine.swift <<'EOF'
import Foundation

public enum RuntimeKind: String { case mediaPipe = "litert-lm", llamaCpp = "llama.cpp", executorch, mlxSwift = "mlx-swift" }
public protocol LLMRuntime {}
final class MediaPipeRuntime: LLMRuntime { static let launchBackend = 0; init(backend: Int) {} }
struct ModelInfo { let id: String, hfRepoId: String, primaryFile: String }
enum ModelCatalog {
    static let llamaCpp: [ModelInfo] = [], executorch: [ModelInfo] = [], mlx: [ModelInfo] = []
    static let liteRTLM = [ModelInfo(id: "org/a", hfRepoId: "org/a", primaryFile: "a.litertlm")]
}
enum HFDownloader {
    static func modelDirectory(runtime: RuntimeKind, hfRepoId: String) -> URL {
        DDPHarness.documents.appendingPathComponent("models/\(runtime.rawValue)/org__a")
    }
}
final class ResultStore: @unchecked Sendable {
    static let shared = ResultStore()
    let resultsDirectory = DDPHarness.documents.appendingPathComponent("results", isDirectory: true)
}
enum StandIn {
    enum Heat { case nominal, fair, serious, critical }
    static let start = Date(), warm = Double(ProcessInfo.processInfo.environment["WARM_SECONDS"] ?? "0")!
}
extension ProcessInfo {
    var thermalState: StandIn.Heat { Date().timeIntervalSince(StandIn.start) < StandIn.warm ? .fair : .nominal }
}
enum ThermalMonitor { static func describe(_ state: StandIn.Heat) -> String { "\(state)" } }
enum HeadlessAutoRun {
    struct Spec { var runtime: RuntimeKind, modelId: String, runs: Int, words: [String], mlxPair: (any LLMRuntime)? = nil }
    static func specFromLaunchArgs(_ args: [String]) -> Spec? {
        func value(_ flag: String) -> String { args[args.firstIndex(of: flag)! + 1] }
        return Spec(runtime: RuntimeKind(rawValue: value("--runtime"))!, modelId: value("--model-id"),
                    runs: Int(value("--runs"))!, words: args)
    }
}
struct HeadlessRun {
    let spec: HeadlessAutoRun.Spec, runtime: any LLMRuntime
    let log: @MainActor (String) -> Void, finish: @MainActor (Int32) -> Void
    @MainActor func runAll() async {
        for run in 1...spec.runs {
            log("RUN \(run) task=\(spec.words[spec.words.firstIndex(of: "--task")! + 1])")
            let name = "\(spec.words.last!)-\(run).json"
            try! Data("{}".utf8).write(to: ResultStore.shared.resultsDirectory.appendingPathComponent(name))
        }
        finish(0)
    }
}
EOF
cat > main.swift <<'EOF'
import Foundation

_ = StandIn.start
Task { @MainActor in
    let outcome = await DDPHarness.runFromDocuments()
    FileHandle.standardError.write(Data("code=\(outcome.code.map { "\($0)" } ?? "-") records=\(outcome.newFiles.count) \(outcome.failure ?? "")\n".utf8))
    exit(0)
}
dispatchMain()
EOF
"$swiftc" -swift-version 5 -suppress-warnings -o app "$repo"/ios/BenchmarkApp/SourcesDDP/DDP{Harness,Launch}.swift Engine.swift main.swift

phone() {  # a new phone: the model, one file of an earlier run in out/, and the words of the arguments file
  rm -rf "${work:?}/home"
  mkdir -p home/Documents/{out,results,models/litert-lm/org__a}
  echo weights > home/Documents/models/litert-lm/org__a/a.litertlm
  echo earlier > home/Documents/out/earlier.txt
  words "short-chat" file > home/Documents/yardstick_args.json
}
words() { printf '["--yardstick-autorun","--runtime","litert-lm","--model-id","org/a","--runs","2","--task","%s","--label","%s"]' "$1" "$2"; }
launch() { env HOME="$work/home" CFFIXED_USER_HOME="$work/home" XDG_DOCUMENTS_DIR="$work/home/Documents" "$@" ./app 2>&1 >/dev/null; }
is() { [ "$2" = "$3" ] || { printf 'test_launch: %s\n  is      %s\n  expected %s\n' "$1" "$2" "$3" >&2; exit 1; }; }
out() { (cd home/Documents/out && for f in *; do printf '%s=%s ' "$f" "$(tr '\n' '|' < "$f")"; done); }

phone
is "the arguments file, no variable" "$(launch A=1)" "code=0 records=2 "
is "its files: the earlier run's are gone" "$(out)" "console.txt=YARDSTICK_NOTE thermal_gate waited_s=0 state=nominal|RUN 1 task=short-chat|RUN 2 task=short-chat| records.txt=file-1.json|file-2.json| thermal_gate.txt=waited_s=0|state=nominal|timed_out=0| yardstick.done=0| "

phone
rm home/Documents/yardstick_args.json
is "no words at all" "$(launch A=1 | cut -d' ' -f1-4 | sed 's/ *$//')" "code=- records=0 no $work/home/Documents/yardstick_args.json;"
for n in 1 2; do
  is "launch a-$n, words from the environment" "$(launch YARDSTICK_DDP_LAUNCH=a-$n YARDSTICK_DDP_ARGS="$(words 'say \"{x}\"' "a$n")")" "code=0 records=2 "
done
is "both launches keep their files" "$(cd home/Documents/out && echo *)" "a-1.console.txt a-1.records.txt a-1.thermal_gate.txt a-1.yardstick.done a-2.console.txt a-2.records.txt a-2.thermal_gate.txt a-2.yardstick.done earlier.txt"
is "each names its own records" "$(cd home/Documents/out && cat a-1.records.txt a-2.records.txt | tr '\n' ' ')" "a1-1.json a1-2.json a2-1.json a2-2.json "
is "the words arrive as they are" "$(grep RUN home/Documents/out/a-2.console.txt | tail -1)" 'RUN 2 task=say "{x}"'

is "words that are no list" "$(launch YARDSTICK_DDP_ARGS='{"a": 1}')" "code=- records=0 YARDSTICK_DDP_ARGS is not a non-empty JSON array of strings"
is "the longest wait" "$(launch WARM_SECONDS=60 YARDSTICK_DDP_WAIT=1 YARDSTICK_DDP_LAUNCH=w YARDSTICK_DDP_ARGS="$(words short-chat w)")" "code=0 records=2 "
is "the wait is written down" "$(tr '\n' ' ' < home/Documents/out/w.thermal_gate.txt)" "waited_s=1 state=fair timed_out=1 "
echo "test_launch: OK"
