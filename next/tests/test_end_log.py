"""The clocks of individual calls in shared logs."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.fields import RAN_ON
from next.measurements import measurements
from next.tests.clock_inputs import setUpModule
from next.tests.test_elapsed import NATIVE, old, passes, timed
from next.tests.test_choose import LISTS, choose, read_lists, run, sample


def observer(prompt=100):
    stats = dict(prompt_tokens=prompt, generated_tokens=40, inference_start_ms=1000,
                 prompt_eval_end_ms=1100, first_token_ms=1150, inference_end_ms=3100,
                 prefill_token_per_sec=1000, decode_token_per_sec=20)
    return 'PyTorchObserver ' + json.dumps(stats) + '\n'


def et(n, elapsed, body='', suffix=''):
    start = 1000000 + 5 * n
    return (f'ET_PASS pass={n} passes=2 rest_s=0 process_started_at=1000000.000\n{body}'
            f'ET_PASS_END pass={n} started_at={start}.000 first_token_at={start}.150 '
            f'ended_at={start+2}.{elapsed}{suffix}\n')


def ort(n, generated=40):
    start = 1000000 + 5 * n
    return (f'ORTGENAI_PASS pass={n} passes=2 rest_s=0 process_started_at=1000000.000 '
            f'loaded_at=1000000.200 started_at={start}.000 first_token_at={start}.150 '
            f'ended_at={start+2}.10{n}\n'
            f'ORTGENAI prompt_tokens=100 gen_tokens={generated} prefill_ms=100.000 ttft_ms=150.000 '
            'decode_ms_total=1950.000 decode_tps=20.000 stop=budget generator_ms=12.345\n'
            '[OUTPUT BEGIN]answer[OUTPUT END]\n')


def server(n, duration, count=40, windows=True):
    timings = dict(prompt_n=100, predicted_n=count, prompt_ms=100, predicted_ms=1950,
                   prompt_per_second=1000, predicted_per_second=20, cache_n=0)
    final = dict(choices=[dict(finish_reason="length", index=0, delta={})], timings=timings)
    tag = '000 ceilings' if windows else '000000'
    return (f'===TWO_PASS pass {n} start 17980000{n}0.{tag}===\n'
            f'===TWO_PASS pass {n} end 17980000{n}2.{duration}===\n',
            f'===TWO_PASS answer {n}===\ndata: {json.dumps(final)}\n\ndata: [DONE]\n\n')


def two_pass(**kwargs):
    a, first = server(1, '213', windows=kwargs.get('windows', True))
    b, second = server(2, **kwargs)
    return ('===TWO_PASS launch 1798000000.000===\n===TWO_PASS ready 1798000009.000===\n'
            + a + b + first + second + '===TWO_PASS server log===\n===TWO_PASS stopped 0 ok===\n')


def slot(task, end, rate='20.00'):
    def line(stamp, event, body):
        return f'0.{stamp} I slot {event}: id  0 | task {task} | {body}\n'
    return (line('01.000.000', '  operator()', 'new prompt, n_ctx_slot = 2048, task.n_tokens = 100')
            + line('01.001.000', 'print_timing', 'prompt eval time = 100.00 ms / 100 tokens (1000.00 tokens per second)')
            + line('03.049.000', 'print_timing', f'  eval time = 1950.00 ms / 40 tokens ({rate} tokens per second)')
            + line(end, '     release', 'stop processing: n_tokens = 139, truncated = 0'))


def package(**change):
    fields = dict(last_prefill_token_count=100, last_decode_token_count=40,
                  last_prefill_tokens_per_second=1000, last_decode_tokens_per_second=20, seconds=2.25)
    return 'LITERTLM_RUN ' + json.dumps(dict(fields, **change)) + '\n'


class Ends(unittest.TestCase):
    def test_log_return_and_sum_with_the_same_time(self):
        d = old('litert-lm-cpu', 'Linux', NATIVE, dict(run=1))
        self.check_time(d, package(seconds=2.1), 2100)
        self.check_time(d, None, 2100, made=True)

    def check_time(self, d, log, ms, made=False):
        p = passes(d, log)[0]
        expected = timed(ms) if ms else None
        if expected and made:
            expected['made'] = True
        self.assertEqual(p['values'].get('total_ms'), expected)
        self.assertEqual(measurements(p).get('total_ms'), expected)

    def test_one_observer(self):
        for system in ('macOS', 'Android'):
            d = old('executorch-xnnpack', system, conditions=dict(executorchRunner='llama_main'))
            self.check_time(d, observer(), 2100)
            clocks = dict(prompt_tokens=100, generated_tokens=40, inference_start_ms=1000, inference_end_ms=3100)
            self.check_time(d, 'PyTorchObserver ' + json.dumps(clocks), 2100)
            for log in (observer(99), observer()[:-3], observer() * 2):
                self.check_time(d, log, 2150, made=True)

    def test_executorch_pass(self):
        d = old('executorch-xnnpack', 'Android', conditions=dict(iterationIndex=2, executorchRunner='llama_main'))
        first = '===ENGINE_OUTPUT===\n' + et(1, '170', observer())
        second = et(2, '180', observer())
        both = first + second + 'ET_PASSES_END passes=2\n'
        self.check_time(d, both + '===ENGINE_STDERR===\n' + both, 2180)
        self.check_time(dict(d, conditions=dict(d['conditions'], iterationIndex=1)), both, 2170)       # its own span, though the next one is there too
        for log in (first, first + second.split('ET_PASS_END')[0], first + et(2, '180', observer(99)),
                    first + 'ET_PASSES_END passes=2\n' + second,
                    first + second.replace('END pass=2', 'END pass=1'), first + second * 2):
            self.check_time(d, log, 2150, made=True)

    def test_executorch_gemma(self):
        d = old('executorch-xnnpack', 'Android', conditions=dict(iterationIndex=2, executorchRunner='gemma4_e2e_runner'),
                firstTokenLatencyMS=100, questionToFirstTokenMS=150)
        info = ' prompt_tokens=100 generated_tokens=40 prefill_ms=100.000 generation_ms=2000.000'
        first = et(1, '201', suffix=info)
        second = et(2, '202', suffix=info)
        self.check_time(d, first + second, 2202)
        for log in (first, first + second[:-28], first + second.replace('2000.000', '1900.000')):
            self.check_time(d, log, 2150, made=True)

    def test_onnx_generator_once(self):
        d = old('onnxruntime-genai-cpu', 'Android', conditions=dict(iterationIndex=2, engineReport=dict(generator_ms=12.345)),
                questionToFirstTokenMS=162.345)
        good = ort(1) + ort(2) + 'ORTGENAI_PASSES_END passes=2\n'
        for whole in (162.345, None):
            d['metrics']['questionToFirstTokenMS'] = whole
            self.check_time(d, good, 2114.345)
            for log in (ort(1), ort(1) + ort(2, 39), good.replace('generator_ms=12.345', ''),
                        good.rsplit('[OUTPUT END]', 1)[0], good.replace('12.345', '12.456'),
                        good.split('gen_tokens=40')[0], good.replace('pass=2', 'pass=1')):
                self.check_time(d, log, 2112.345, made=True)

    def test_mac_worker(self):
        d = old('onnxruntime-genai-cpu', 'macOS', conditions=dict(runIndex=2),
                decodeSeconds=1.95, totalGenerationTimeSeconds=2.16, generatorSeconds=.1)
        log = '[worker stdout] READY 1\n[worker stdout] DONE 1\n[worker stdout] READY 2\n[worker stdout] DONE 2\n'
        self.check_time(d, log, 2160)
        d['metrics'].update(loadTimeSeconds=1.175)         # loading the model is no part of the call
        self.check_time(d, log, 2160)
        del d['metrics']['totalGenerationTimeSeconds']
        self.check_time(d, log, 2100, made=True)
        self.check_time(d, log.split('READY 2')[0], 2100, made=True)
        d['metrics'].update(totalGenerationTimeSeconds=2.16, decodeTokensPerSecond=None, decodeSeconds=None)
        self.check_time(d, log, 2160)

    def test_windows_client(self):
        d = old('llama.cpp-cuda', 'Windows', conditions=dict(iterationIndex=2), firstTokenLatencyMS=100)
        d['engineVersion'] = 'b13368'
        log = two_pass(duration='201')
        self.check_time(d, log, 2201)
        for cut in (log.split('answer 2')[0], log.rsplit('data: [DONE]', 1)[0], log.replace('2 end', '1 end'),
                    two_pass(duration='201', count=41), log.replace('answer 2', 'answer 1')):
            self.check_time(d, cut, 2050, made=True)

    def test_android_client_limit(self):
        d = old('llama.cpp-gpu', 'Android', conditions=dict(iterationIndex=2), firstTokenLatencyMS=100)
        d['engineVersion'] = 'b13368'
        for duration, ms in (('102000', 2050), ('049999', 2050), ('049998', None)):
            self.check_time(d, two_pass(duration=duration, windows=False), ms, made=True)
        self.check_time(d, two_pass(duration='040000', windows=False, count=39), 2050, made=True)

    def test_linux_slot(self):
        d = old('llama.cpp', 'Linux', conditions=dict(run=2), firstTokenLatencyMS=100)
        d['engineVersion'] = 'b13368'
        first = slot(0, '03.084.000')
        short = slot(41, '03.040.000')
        task = short.replace('  operator()', 'launch_slot_').replace('new prompt,', 'processing task,')
        self.check_time(d, first + task, None)
        self.check_time(d, first + slot(41, '03.055.000'), 2050, made=True)
        self.check_time(d, first + short, None)
        for log in (first, first + short.split('release')[0], first + short.replace('20.00', '21.00')):
            self.check_time(d, log, 2050, made=True)

    def test_rounded_cli_rates(self):
        d = old('llama.cpp', 'Android', firstTokenLatencyMS=None)
        d['engineVersion'] = 'b11469'
        d['metrics']['decodeTokensPerSecond'] = 19.9
        body = slot(0, '03.056.100', '19.94').replace('1950.00', '1955.87')
        log = body + '[ Prompt: 1000.0 t/s | Generation: 19.9 t/s ]\n'
        self.check_time(d, log, 2055.87, made=True)
        self.check_time(d, log.replace('19.94', '17.50'), 2059.79899497, made=True)
        self.check_time(d, log.replace('056.100', '051.100'), None)

    def test_text_of_the_reply_inside_a_line(self):
        """The program prints the reply and its log into one stream: a word can stand between the stamp of a line and the rest."""
        for system, runtime in (('Android', 'llama.cpp-gpu'), ('Windows', 'llama.cpp-cuda'), ('Linux', 'llama.cpp')):
            d = old(runtime, system, conditions=dict(run=1), firstTokenLatencyMS=100)
            d['engineVersion'] = 'b11469'
            for end, ms in (('03.055.000', 2050), ('03.040.000', None)):
                body = slot(0, end)
                for log in (body, body.replace(f'0.{end} I slot', f'0.{end}  theI slot'), body.replace('0.03.049.000 I', 'me 0.03.049.000 it isI'),
                            body.replace(f'0.{end} I slot', f'0.{end} I  alsoslot'), body.replace(f'0.{end} I slot', f'0.{end} \r\n\r\nI slot'),
                            body.replace('0.03.049.000 I ', '0.03.049.000 I \n\n').replace('\n', '\r\n')):
                    with self.subTest(system=system, end=end, log=log[-90:]):
                        self.check_time(d, log, ms, made=True)
            # A second stamp in the line is the one that belongs to it.
            self.check_time(d, slot(0, '03.055.000').replace('0.03.055.000 I', '0.03.040.000 it is 0.03.055.000 I'), 2050, made=True)

    def test_windows_program(self):
        """The older program for one prompt prints two rounded speeds, and in its log the times to more places."""
        d = old('llama.cpp-gpu', 'Windows', conditions=dict(run=1), firstTokenLatencyMS=None)
        d['engineVersion'] = 'b11721'
        d['metrics']['decodeTokensPerSecond'] = 19.9
        log = slot(0, '03.056.100', '19.94').replace('1950.00', '1955.87') + '[ Prompt: 1000.0 t/s | Generation: 19.9 t/s ]\n'
        self.check_time(d, log, 2055.87, made=True)
        self.check_time(d, log.replace('056.100', '051.100'), None)
        self.check_time(d, log.replace('19.94', '17.50'), 2059.79899497, made=True)       # the log of another call

    def test_package_call(self):
        d = old('litert-lm-cpu', 'Linux', NATIVE, dict(run=2))
        first = package(seconds=2.50)
        self.check_time(d, first + package(), 2250)
        self.check_time(d, first + package(seconds=2.09), 2090)
        for log in (first, first + package()[:-2], first + package(last_decode_token_count=39),
                    first + package(last_prefill_tokens_per_second=999), first + package(**{'pass': 1})):
            self.check_time(d, log, 2100, made=True)

    def test_whole_millisecond_limit(self):
        d = old('litert-lm-cpu', 'Linux', NATIVE, dict(runSeconds=2.099))
        self.check_time(d, None, 2100, made=True)
        d['conditions']['runSeconds'] = 2.098
        self.check_time(d, None, None)

    def test_console_step_precision(self):
        d = old('litert-lm-cpu', 'Android', NATIVE, dict(iterationIndex=1))
        def console(us):
            return ('I0000 00:00:1000000.000000  7 file.cc:1] Creating engine\n'
                    'I0000 00:00:1000001.000000  7 file.cc:2] Creating conversation\n'
                    'I0000 00:00:1000001.000000  7 file.cc:3] Running single-turn conversation\n'
                    f'I0000 00:00:1000003.{us:06}  7 file.cc:4] BenchmarkInfo:\n'
                    '  Init to first token: 1.20 s\n'
                    '  Prefill Turn 1: Processed 100 tokens in 100ms duration.\n'
                    '  Prefill Speed: 1000.00 tokens/sec\n'
                    '  Decode Turn 1: Processed 40 tokens in 2000ms duration.\n'
                    '  Decode Speed: 20.00 tokens/sec\n')
        self.check_time(d, console(95001), 2100, made=True)
        self.check_time(d, console(94999), None)

    def test_pause(self):
        for rt in ('core-ai', 'llama.cpp', 'mlx-swift', 'mlx-lm'):
            d = old(rt, task=NATIVE, wallSeconds=3, wallSecondsBeforeRequest=.06)
            self.check_time(d, None, 2940)

    def test_ran_on(self):
        clocks = dict(stopReason='length', totalGenerationTimeSeconds=3, streamedChunkCount=40,
                      promptTokensPerSecondWallClock=500, decodeTokensPerSecondWallClock=20)
        for system in ('iOS', 'macOS'):
            d = old('litert-lm', system, conditions=dict(run=1), harnessStamp='protocol-4', **clocks)
            for _ in range(2):
                p = passes(d, None)[0]
                self.assertTrue(p.get('ran_on'))
                self.assertNotIn('total_ms', p['values'])
                self.assertNotIn('total_ms', measurements(p))
                self.assertIn('decode_tps', p['values'])
                d['metrics'].pop('decodeTokensPerSecondWallClock', None)      # nobody knows when the last text came
        d = old('litert-lm', 'Linux', conditions=dict(run=1), **clocks)
        self.assertFalse(passes(d, package())[0].get('ran_on'))     # a program of its own there, and no app that cuts
        d['metrics']['harnessStamp'] = 'protocol-4+litert-cap-engine'
        self.assertFalse(passes(d, package())[0].get('ran_on'))
        self.check_time(d, package(), 3000)

    def test_how_late_the_call_came_back(self):
        """The last text comes after 0.2 s of prompt and 39 steps of 50 ms. Only an engine without a limit goes on from there."""
        for after, cut in ((60 * 2.15, True), (.1, True), (.026, True), (.024, False), (0, False)):
            for runtime in ('litert-lm', 'llama.cpp', 'mlx-swift', 'core-ai', 'executorch', 'onnxruntime-genai'):
                d = old(runtime, 'iOS', conditions=dict(run=1), harnessStamp='protocol-4', stopReason='length', streamedChunkCount=40,
                        totalGenerationTimeSeconds=2.15 + after, promptTokensPerSecondWallClock=500, decodeTokensPerSecondWallClock=20)
                p, = passes(d, None)
                with self.subTest(runtime=runtime, after=after):
                    self.assertEqual(bool(p.get('ran_on')), cut and runtime == 'litert-lm')
                    self.assertEqual('total_ms' in measurements(p), not p.get('ran_on'))

    def test_such_a_number_in_no_view(self):
        """An older one stands in no view, and says it all the same."""
        ran = sample(10, None)
        ran.update(ran_on=True, total_unavailable=True)
        view, _, where = choose([run('old', passes=[ran]), run('new', release=2, speed=20, day='2026-02-02')], read_lists.read(LISTS))
        n, cell = view['numbers'][str(where['old'][0])], view['rows'][0]['cells']['reed']
        self.assertEqual({i for ms in cell['show'].values() for i in ms.values()}, set(where['new']))
        self.assertIn('Total time: ' + RAN_ON['all'], n['words'])
        self.assertNotIn('total_ms', n['values'])

    def test_no_time_where_the_engine_ran_on(self):
        lists = read_lists.read(LISTS)
        for cut, said in (((0, 1, 2), RAN_ON['all']), ((1,), RAN_ON['some'])):
            def runs(ran=()):
                ps = [sample(10, 100), sample(10, 120), sample(10, 110)]
                for i in ran:
                    del ps[i]['values']['total_ms']
                    ps[i].update(ran_on=True, total_unavailable=True)
                return [run('a', passes=ps[:2]), run('b', passes=ps[2:]), run('c', runtime='ash')]
            view, pairs, _ = choose(runs(cut), lists)
            n, = [n for n in view['numbers'].values() if n['runtime'] == 'reed']
            self.assertNotIn('total_ms', n['values'])
            self.assertIn('Total time: ' + said, n['words'])
            self.assertNotIn('ran_on', n)
            cell = view['rows'][0]['cells']['reed']
            self.assertEqual(cell['why']['*']['total_ms'], said[0].upper() + said[1:])
            self.assertEqual({w for m, w in cell['why']['*'].items() if m != 'total_ms'}, {'Not part of this measurement'})
            before, all_pairs, _ = choose(runs(), lists)
            shown = before['rows'][0]['cells']['reed']['show']
            self.assertEqual(cell['show'], {v: {m: i for m, i in ms.items() if m != 'total_ms'} for v, ms in shown.items()})
            self.assertEqual([p for p in all_pairs if p['measure'] != 'total_ms'], [p for p in pairs if p['measure'] != 'total_ms'])

    def test_a_later_prompt_of_the_same_call(self):
        d = old('litert-lm-gpu', 'Android', NATIVE, dict(iterationIndex=1), promptTokenCount=250, promptTokensPerSecond=750)
        log = ('BenchmarkInfo:\n'
               '  Prefill Turn 1: Processed 100 tokens in 100ms duration.\n    Prefill Speed: 1000.00 tokens/sec.\n'
               '  Prefill Turn 2: Processed 150 tokens in 200ms duration.\n    Prefill Speed: 750.00 tokens/sec.\n'
               '  Decode Turn 1: Processed 40 tokens in 2000ms duration.\n    Decode Speed: 20.00 tokens/sec.\n')
        self.check_time(d, log, 2100, made=True)
        self.check_time(d, log.replace('750.00', '751.00'), 2333.33333333, made=True)       # the log of another call

    def test_printed_times_before_rounded_speeds(self):
        d = old('llama.cpp', 'Android', NATIVE, dict(iterationIndex=1), firstTokenLatencyMS=None)
        log = '[ Prompt: 1000.0 t/s | Generation: 20.0 t/s ]\n' + slot(1, '04.000.000').replace('100.00 ms', '100.04 ms').replace('1950.00 ms', '2000.90 ms')
        self.check_time(d, log, 2100.94, made=True)

    def test_half_a_unit(self):
        from next.read.elapsed_log import agrees
        self.assertTrue(agrees('20.0', 20.05))
        self.assertTrue(agrees('20.0', 19.95))
        self.assertFalse(agrees('20.0', 20.051))


if __name__ == "__main__":
    unittest.main()
