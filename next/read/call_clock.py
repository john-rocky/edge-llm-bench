"""Return times and limits from the clocks around an engine call."""
from ..measurements import exact, valid as positive
from .elapsed_log import amount
from .identity import word


def request_time(m, runtime, native):
    """The wall clock can include a pause before the request."""
    pause = m.get('wallSecondsBeforeRequest', .05 if native and runtime.startswith('core-ai') else 0)
    wall = amount(m.get('wallSeconds'))
    if wall and type(pause) in (float, int) and (pause == 0 or positive(pause)) and wall > exact(pause):
        return 1000 * (wall - exact(pause))


def returned(m, c, runtime, native):
    """A wider clock can disprove a sum. Allow a millisecond for whole-ms stamps."""
    limits = [amount(c.get('generateWallMS')), request_time(m, runtime, native)]
    for seconds in (m.get('totalGenerationTimeSeconds'), c.get('launchWallSeconds'), c.get('runSeconds')):
        if positive(seconds):
            limits.append(1000 * exact(seconds))
    return min((t + 1 for t in limits if t), default=None)


def ran_on(m, last):
    """Did the engine go on after the app had its tokens? Without a limit of its own it does, and the call comes back whole steps after the last text."""
    end, rate = m.get('totalGenerationTimeSeconds'), amount(m.get('decodeTokensPerSecondWallClock'))
    if m.get('stopReason') != 'length' or '+litert-cap-engine' in word(m.get('harnessStamp')) or not positive(end):
        return False
    return not (last and rate) or 1000 * exact(end) - last > 500 / rate


def came_back(d, m, c, native, cut):
    """The moment at which this very call came back, in ms from the question. None where no clock of the record runs from the question to there."""
    runtime, seconds = word(d.get('runtime')), None
    if cut:
        return None         # The engine went on past the reply that the record tells of.
    if 'wallSecondsBeforeRequest' in m and 'wallSeconds' in m:
        return request_time(m, runtime, native)
    if runtime.startswith('mlx-lm'):
        seconds = m.get('wallSeconds') if native else c.get('launchWallSeconds')
    elif not native:
        seconds = m.get('totalGenerationTimeSeconds')
        if seconds is None and runtime.startswith('litert-lm'):
            return amount(c.get('generateWallMS'))
    elif runtime.startswith(('mlx', 'llama.cpp')) or '+litert-one-engine' in word(m.get('harnessStamp')):
        seconds = m.get('wallSeconds')
    return 1000 * exact(seconds) if positive(seconds) else None
