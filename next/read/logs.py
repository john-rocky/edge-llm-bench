"""The logs that a record names, and GPU evidence in CPU consoles."""
import os
import re
from functools import lru_cache
from pathlib import Path
from .identity import word, mapping

GPU = re.compile(r'metal|mtl\d*|vulkan\d*|opencl|cuda\d*|\bgpu\b',re.I)
BUFFER = re.compile(r'\bbuffer\b(?:\s+size)?\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:[kmgt]?i?b\b|bytes?\b|$)',re.I)
USE = re.compile(r'\b(?:used|using|executed|dispatch(?:ed|ing)?|running)\b',re.I)

@lru_cache(maxsize=128)
def evidence(path):
    try:
        with path.open(encoding='utf-8', errors='replace') as stream:
            text = stream.read()
            lower = text.lower()
            if 'buffer' not in lower and 'pipeline' not in lower:
                return None
            for line in text.splitlines():
                lower=line.lower()
                if "buffer" not in lower and "pipeline" not in lower: continue
                if not GPU.search(line): continue
                if (size:=BUFFER.search(line)) and float(size[1])>0: return line.strip()
                if ('pipeline' in line.lower() and USE.search(line) and
                    not re.search(r'look.?up|looked up|dummy|unused|not used|compiled',line,re.I)):
                    return line.strip()
    except OSError: pass


def lies(root,path,name):
    """Where the file lies that a record names: beside the record, or at the name read from root or from a folder above it (the
    checkout in which the record was written). Never outside root, so that a copy of a folder says what the folder says."""
    head=str(root)+os.sep
    for place in [name] if name.startswith('/') else beside(root,path,name):
        text=os.path.normpath(place)
        place=Path(text)
        if (text.startswith(head) or place.is_relative_to(root)) and place.is_file(): return place


def beside(root,path,name):
    """The places of a name that is no whole path, each made when the one before it held no file."""
    yield path.parent/name
    for above in (root,*list(root.parents)[:8]): yield above/name
    yield root/name.removeprefix('results/raw/')


def named(root,path,d):
    """Resolve log and decoded-text paths for the legacy scripts, which search beside the record and in their checkout.
    Omit references that cannot be resolved under root."""
    prov=mapping(d.get('provenance'))
    names=[k for k in ('rawLog','stderrLog','stdoutLog','consoleLog','logcat','decodedText') if word(prov.get(k))]
    found={k:lies(root,path,word(prov[k])) for k in names}
    return dict(d,provenance={k:v for k,v in prov.items() if k not in found}|{k:str(p) for k,p in found.items() if p}) if names else d


def helped(root,path,d):
    prov=mapping(d.get('provenance'))
    for k in ('rawLog','stderrLog','stdoutLog','consoleLog','logcat'):
        place=word(prov.get(k)) and lies(root,path,word(prov[k]))
        if place and (found:=evidence(place)): return found
    stem=re.split(r'_\d{4}-\d\d-\d\dT',path.stem)[0].replace('.','_')
    for parent in (path.parent,path.parent.parent):
        if parent != root.parent and (found:=evidence(parent/('console_'+stem+'.txt'))): return found
