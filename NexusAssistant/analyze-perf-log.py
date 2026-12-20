import re
import sys

LOGFILE = sys.argv[1] if len(sys.argv) > 1 else None

def parse_log(path):
    with open(path) as f:
        lines = f.readlines()

    turns = []
    current = {}
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue

        # ts event model=X duration_ms=1234
        key_vals = {}
        for part in parts[1:]:
            if '=' in part:
                k, v = part.split('=', 1)
                key_vals[k] = v

        if 'model' not in key_vals or 'duration_ms' not in key_vals:
            continue

        turn = {
            'ts': parts[0],
            'event': parts[1],
            'model': key_vals['model'],
            'duration_ms': int(key_vals['duration_ms']),
            'duration_s': int(key_vals['duration_ms']) / 1000.0,
        }
        turns.append(turn)

    return turns

def summarize(turns):
    print(f'Total events: {len(turns)}')

    models = {}
    for t in turns:
        m = t['model']
        if m not in models:
            models[m] = []
        models[m].append(t)

    for m, mturns in models.items():
        total_ms = sum(t['duration_ms'] for t in mturns)
        print(f'\nModel: {m}')
        print(f'  Total time: {total_ms / 1000.0:.1f}s')
        print(f'  Events: {len(mturns)}')

        # Look for longest operations
        response = max(
            (t for t in mturns if t['event'] == 'response'),
            key=lambda t: t['duration_ms'],
            default=None,
        )
        if response:
            print(f'  Slowest response: {response["duration_s"]:.1f}s')

        slowest_tool = max(
            (t for t in mturns if t['event'].startswith('tool:')),
            key=lambda t: t['duration_ms'],
            default=None,
        )
        if slowest_tool:
            print(f'  Slowest tool: {slowest_tool["event"]} ({slowest_tool["duration_s"]:.1f}s)')

if LOGFILE:
    turns = parse_log(LOGFILE)
    summarize(turns)
else:
    print('Usage: python analyze-perf-log.py <log-file>')
