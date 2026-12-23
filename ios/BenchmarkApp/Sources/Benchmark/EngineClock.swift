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
