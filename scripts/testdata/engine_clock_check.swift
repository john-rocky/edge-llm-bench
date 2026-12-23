// Compiled with ios/BenchmarkApp/Sources/Benchmark/EngineClock.swift by scripts/test_engine_clock.sh.
import Foundation

@main struct Check {
    static func main() {
        var failed = 0
        func check(_ what: String, _ ok: Bool) { if !ok { failed += 1; print("FAIL \(what)") } }
        func near(_ a: Double?, _ b: Double) -> Bool { a.map { abs($0 - b) < 1e-9 } ?? false }

        // The engine opened at 100.01 and took 2 s; our call lasted from 100.00 to 102.05.
        let opening = EngineOpening(called: 100, returned: 102.05)
        // Pass 1 was called at 103 and had its first token at 103.4; pass 3 at 110 and 110.4.
        let first = opening.moment(after: 103.4 - 100.01, openingTook: 2)
        let third = opening.moment(after: 110.4 - 100.01, openingTook: 2)
        check("slack is what our call lasted beyond the opening", near(first?.slack, 0.05))
        check("never earlier than the token", (first?.at ?? 0) >= 103.4 && (third?.at ?? 0) >= 110.4)
        check("late by the slack at most", (first?.at ?? 1e9) <= 103.45 + 1e-9 && (third?.at ?? 1e9) <= 110.45 + 1e-9)
        check("pass 3 is not charged for the passes before it", near(third.map { $0.at - 110 }, first!.at - 103))
        // A counter the engine did not fill, and clocks that do not fit, give nothing.
        check("no span", opening.moment(after: 0, openingTook: 2) == nil)
        check("no opening time", opening.moment(after: 3, openingTook: 0) == nil)
        check("an opening longer than our call", opening.moment(after: 3, openingTook: 2.5) == nil)

        // The first decode step. Pass 1 was sent at 103: 0.01 s for its text, 0.3 s for the prompt, 0.09 s for the step.
        let one = opening.firstStepAtMost(sent: 103, span: 103.4 - 100.01, openingTook: 2, promptTook: 0.3)
        let three = opening.firstStepAtMost(sent: 110, span: 110.4 - 100.01, openingTook: 2, promptTook: 0.3)
        check("at least the step", (one ?? 0) >= 0.09 && (three ?? 0) >= 0.09)
        check("at most the step, the text and the slack", (one ?? 9) <= 0.09 + 0.01 + 0.05 + 1e-9)
        check("pass 3 has the step of pass 1", near(three, one!))
        check("an engine of its own: the span less opening and prompt",
              near(EngineOpening.firstStepAtMost(afterOpeningThatTook: 2, span: 2.42, promptTook: 0.3), 0.12))
        check("no prompt time, no step", opening.firstStepAtMost(sent: 103, span: 3.39, openingTook: 2, promptTook: 0) == nil)
        check("a prompt longer than the way to the first token", opening.firstStepAtMost(sent: 103, span: 3.39, openingTook: 2, promptTook: 0.6) == nil)
        let a = SteadyClock.seconds(), b = SteadyClock.seconds()
        check("the clock goes on", b >= a && a > 0)
        print(failed == 0 ? "OK engine clock" : "FAILED \(failed)")
        exit(failed == 0 ? 0 : 1)
    }
}
