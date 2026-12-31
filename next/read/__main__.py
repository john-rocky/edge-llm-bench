import argparse
import json
import sys
from . import read, lists_api

def main():
    parser = argparse.ArgumentParser(description=read.__doc__)
    parser.add_argument('folder')
    parser.add_argument('--out', required=True)
    parser.add_argument('--inputs', required=True)
    parser.add_argument('--lists', action='append')
    args = parser.parse_args()
    lists = lists_api.read(*(args.lists or []))
    if lists.faults: parser.error('\n'.join(lists.faults))
    launches, inputs = read(args.folder, lists)
    for note in lists.notes:
        if note.startswith('Missing next/read/'): print(note,file=sys.stderr)
    with open(args.out, 'w', encoding='utf-8') as stream:
        for row in launches:
            print(json.dumps(row, sort_keys=True, allow_nan=False), file=stream)
    with open(args.inputs, 'w', encoding='utf-8') as stream:
        json.dump(inputs, stream, indent=2, sort_keys=True)
        stream.write('\n')
if __name__ == '__main__': main()
