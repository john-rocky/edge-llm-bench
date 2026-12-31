"""Validity checks which precede the choice of pass."""
import re
from .fields import *
from .identity import mapping, word
from .measure import number
from .records import HELPED

def check(row, d, session):
    meta, c, m = row['_'], mapping(d.get('conditions')), mapping(d.get('metrics'))
    flags, task = c['protocolFlags'] if isinstance(c.get('protocolFlags'), list) else [], row[TASK] or ''
    heat = [word(m.get(k)) for k in ('initialThermalState', 'finalThermalState', 'peakThermalState')]
    hot = next((x for x in heat if x.lower() in ('serious','critical','severe','emergency','shutdown','hot')), '')
    if hot: row[NOTES].append('Thermal state reached ' + hot + '.')
    meta['hot'] = bool(heat[0] and heat[0] == hot)
    if 'backend-not-registered' in flags or c.get('backendRegistered') is False:
        meta['reason'] = 'The requested backend did not run.'
    if m.get('stopReason') == 'error' or d.get('status') in ('error', 'failed'): meta['reason'] = 'The run failed.'
    if task.startswith(('short-chat','long-context')):
        length = number(m.get('promptTokenCount'))
        threshold = 9 if task=='short-chat' else 773 if task=='long-context-1024-gen256' else 0
        if length is not None and length <= threshold: meta['reason'] = 'The prompt did not reach the model.'
        reply = d.get('outputSample', d.get('decodedText'))
        if task not in HELPED and isinstance(reply, str) and len(reply)==200 and re.match(
                r"\W*(?:I am (?:sorry|unable)|I cannot|as an? (?:\w+ )?language model)\b", reply, re.I):
            if not re.search(r'on.device|phone|local|cloud|offline|privacy|\bai\b', reply, re.I):
                meta['reason'] = 'The saved beginning does not establish that the reply answered the question.'
        if isinstance(reply, str) and (not re.search(r'\w', re.sub('<[^>]*>', '', reply)) or
                                      re.search(r'[a-zA-Z]{18}',reply) and re.search(r'([a-zA-Z]{2,16})\1{8,}',reply)):
            meta['reason'] = 'The reply was empty.'
    if task.startswith(('asr-', 'vl-')) and d.get('outputSample') == '': meta['reason'] = 'The reply was empty.'
    if meta['entry'][SOURCE].split('/', 1)[-1] in session.get('incomplete', ()):
        meta['reason'] = 'The session could not verify this record.'
