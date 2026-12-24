import Foundation

/// A steady clock in seconds. It never jumps with the date, so its spans can be set against an engine's own.
public enum SteadyClock {
    public static func seconds() -> Double {
        var t = timespec()
        clock_gettime(CLOCK_MONOTONIC_RAW, &t)
        return Double(t.tv_sec) + Double(t.tv_nsec) / 1_000_000_000
    }
}

/// When an engine's own clock started, on ours: LiteRT-LM counts "init to first token" from the start of its opening to
/// the end of a pass's first decode step (`runtime/engine/io_types.cc`, v0.21.0), so on an engine that serves several
/// passes that span holds the earlier passes too. With the opening placed on our clock it is a moment instead.
public struct EngineOpening: Sendable {
    /// `SteadyClock` just before and just after the call that opened the engine.
    public let called: Double
    public let returned: Double

    public init(called: Double, returned: Double) {
        self.called = called
        self.returned = returned
    }

    /// The moment `span` seconds after the engine's opening began, on our clock, and how much earlier it can have been:
    /// the call lasted a little longer than the engine says its opening took (`openingTook`), and on which side of the
    /// opening that rest lies is not known. The later end is taken. nil when a span is missing (0) or the two clocks
    /// do not fit together.
    public func moment(after span: Double, openingTook: Double) -> (at: Double, slack: Double)? {
        let slack = returned - called - openingTook
        guard span > openingTook, openingTook > 0, slack >= 0 else { return nil }
        return (returned - openingTook + span, slack)
    }

    /// The longest a pass's first decode step can have lasted: from `sent`, our clock just before the pass's message,
    /// to its first token, less the prompt's own time. LiteRT-LM leaves the prompt's last token to that step. The engine
    /// does not say when the prompt started, so what it does before (the message made into tokens) is in the number.
    public func firstStepAtMost(sent: Double, span: Double, openingTook: Double, promptTook: Double) -> Double? {
        guard promptTook > 0, let first = moment(after: span, openingTook: openingTook) else { return nil }
        let step = first.at - sent - promptTook
        return step > 0 ? step : nil
    }

    /// The same for a pass that opened its own engine (`benchmark()`): it counts from the end of the opening, so the
    /// opening of the conversation is in the number too.
    public static func firstStepAtMost(afterOpeningThatTook openingTook: Double, span: Double, promptTook: Double) -> Double? {
        EngineOpening(called: 0, returned: openingTook)
            .firstStepAtMost(sent: openingTook, span: span, openingTook: openingTook, promptTook: promptTook)
    }
}

/// What kept the processors of a Mac busy from one moment to the next: the kernel's own count for the whole machine, and
/// the processor time of this process, which holds the engine. The rest is what other programs used, those that lived for
/// a moment too: a list of processes misses them (`busyOthers`, scripts/mac_host_busy.py, which writes the same keys for
/// the engines that Python starts). In a record: `conditions.hostLoad.pass`.
public struct HostLoad: Codable, Sendable {
    /// The time of all processors together, in 1/100 s, by what they did.
    public struct Ticks: Codable, Sendable {
        public let user, system, idle, nice: UInt32

        public init(user: UInt32, system: UInt32, idle: UInt32, nice: UInt32) {
            self.user = user
            self.system = system
            self.idle = idle
            self.nice = nice
        }
    }

    /// One end of a window.
    public struct Moment: Sendable {
        public let at: Double
        public let ticks: Ticks
        /// Processor seconds of this process so far.
        public let own: Double

        public init(at: Double, ticks: Ticks, own: Double) {
            self.at = at
            self.ticks = ticks
            self.own = own
        }

        /// `nil` where the system does not say, and on an iPhone, where nobody has checked what it says.
        public static func now() -> Moment? {
            #if os(macOS)
            var info = host_cpu_load_info()
            var count = mach_msg_type_number_t(MemoryLayout<host_cpu_load_info>.size / MemoryLayout<integer_t>.size)
            let host = mach_host_self()
            defer { mach_port_deallocate(mach_task_self_, host) }
            let answer = withUnsafeMutablePointer(to: &info) {
                $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) { host_statistics(host, HOST_CPU_LOAD_INFO, $0, &count) }
            }
            var used = rusage()
            guard answer == KERN_SUCCESS, getrusage(RUSAGE_SELF, &used) == 0 else { return nil }
            func seconds(_ t: timeval) -> Double { Double(t.tv_sec) + Double(t.tv_usec) / 1_000_000 }
            return Moment(at: SteadyClock.seconds(),
                          ticks: Ticks(user: info.cpu_ticks.0, system: info.cpu_ticks.1, idle: info.cpu_ticks.2, nice: info.cpu_ticks.3),
                          own: seconds(used.ru_utime) + seconds(used.ru_stime))
            #else
            return nil
            #endif
        }
    }

    public let seconds: Double
    /// Processors in use on average: by every program, by this process, by the others.
    public let busyCores: Double
    public let engineCores: Double
    public let othersCores: Double
    public let ticks: Ticks
    /// The load averages over 1, 5 and 15 minutes at the end of the window.
    public let loadAverage: [Double]

    /// `nil` without both ends.
    public init?(from first: Moment?, to last: Moment?) {
        guard let first, let last, last.at > first.at else { return nil }
        let span = last.at - first.at
        func rounded(_ value: Double) -> Double { (value * 1000).rounded() / 1000 }
        // the counters start again at 2^32
        let ticks = Ticks(user: last.ticks.user &- first.ticks.user, system: last.ticks.system &- first.ticks.system,
                          idle: last.ticks.idle &- first.ticks.idle, nice: last.ticks.nice &- first.ticks.nice)
        let busy = (Double(ticks.user) + Double(ticks.system) + Double(ticks.nice)) / 100 / span
        let engine = (last.own - first.own) / span
        var load = [Double](repeating: 0, count: 3)
        getloadavg(&load, 3)
        self.seconds = rounded(span)
        self.busyCores = rounded(busy)
        self.engineCores = rounded(engine)
        self.othersCores = rounded(max(busy - engine, 0))
        self.ticks = ticks
        self.loadAverage = load.map { ($0 * 100).rounded() / 100 }
    }
}
