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

        // The whole machine over a pass of 10 s: 90 s of processor time were used, 80 s of them by the engine.
        func ends(_ ticks: (UInt32, UInt32, UInt32, UInt32), at: Double = 60, own: Double = 85) -> HostLoad? {
            HostLoad(from: .init(at: 50, ticks: .init(user: 1000, system: UInt32.max - 99, idle: 7000, nice: 5), own: 5),
                     to: .init(at: at, ticks: .init(user: ticks.0, system: ticks.1, idle: ticks.2, nice: ticks.3), own: own))
        }
        let load = ends((9000, 800, 14000, 105))    // the count of the system time went over 2^32 on the way
        check("every program", near(load?.busyCores, 9) && near(load?.engineCores, 8) && near(load?.othersCores, 1))
        check("its ticks and its time", load?.ticks.system == 900 && load?.ticks.idle == 7000 && near(load?.seconds, 10))
        check("three load averages", load?.loadAverage.count == 3)
        check("others never use less than nothing", near(ends((9000, 800, 14000, 105), own: 105)?.othersCores, 0))
        check("no time went by", ends((9000, 800, 14000, 105), at: 50) == nil)
        check("one end only", HostLoad(from: nil, to: .init(at: 1, ticks: .init(user: 0, system: 0, idle: 0, nice: 0), own: 0)) == nil)
        #if os(macOS)
        var real: HostLoad?, sum = 0.0
        for _ in 0..<20 {       // one processor for one second, once more when another program took it away for a while
            let begun = HostLoad.Moment.now()
            while SteadyClock.seconds() - (begun?.at ?? 0) < 1 { sum += sin(sum + 1) }
            real = HostLoad(from: begun, to: .now())
            if abs((real?.engineCores ?? 0) - 1) < 0.1 { break }
        }
        let all = real.map { Double($0.ticks.user) + Double($0.ticks.system) + Double($0.ticks.idle) + Double($0.ticks.nice) } ?? 0
        check("this Mac's own ticks are of all its processors", abs(all / 100 - Double(ProcessInfo.processInfo.processorCount)) < 1)
        check("this process used one of them", abs((real?.engineCores ?? 0) - 1) < 0.1 && (real?.busyCores ?? 0) > 0.9 && sum.isFinite)
        #endif
        print(failed == 0 ? "OK engine clock" : "FAILED \(failed)")
        exit(failed == 0 ? 0 : 1)
    }
}
