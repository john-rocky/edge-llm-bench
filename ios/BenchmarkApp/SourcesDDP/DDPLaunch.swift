import Foundation

/// How a launch is told what to run when one lab job launches several apps on one phone, one after the other
/// (ios/ddp/published_app.py). Each launch is a test target with its own environment:
///
///     YARDSTICK_DDP_ARGS    the JSON array of words itself; Documents/yardstick_args.json is not read
///     YARDSTICK_DDP_LAUNCH  the launch's name, put in front of its files in Documents/out/ ("a-1.console.txt"),
///                           which stay there with the files of the launches before it
///     YARDSTICK_DDP_WAIT    the longest wait for a cool phone before run 1, in seconds
///
/// Without them a launch does what it did before: it reads the arguments file, empties Documents/out/ and waits up to
/// ten minutes.
struct DDPLaunch {
    let args: Data?
    let name: String?
    let thermalWait: Int

    init(environment: [String: String] = ProcessInfo.processInfo.environment) {
        args = environment["YARDSTICK_DDP_ARGS"].map { Data($0.utf8) }
        name = environment["YARDSTICK_DDP_LAUNCH"].flatMap { $0.isEmpty ? nil : $0 }
        thermalWait = environment["YARDSTICK_DDP_WAIT"].flatMap { Int($0) } ?? 600
    }

    /// The name of one of this launch's files in Documents/out/.
    func file(_ base: String) -> String { name.map { "\($0).\(base)" } ?? base }
}
