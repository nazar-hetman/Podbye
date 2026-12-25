"""Keep Python's full garbage collections out of a scan.

Millions of findings are live objects, and a full collection looks at every one
of them while all threads stand still. Measured on 1.6 million files: 13 pauses,
3.3 s in all, the longest 0.7 s; on more files they grow. Findings hold no
reference cycles, so there is nothing to collect among them.

The frequent small collections go on as always.
"""
import gc

_NEVER = 1_000_000
_usual = None


def scan_started():
    """No full collection until scan_ended()."""
    global _usual
    if _usual is None:
        _usual = gc.get_threshold()
        gc.set_threshold(_usual[0], _usual[1], _NEVER)


def scan_ended(large: bool):
    """Full collections again. With *large* results, they skip what is there now."""
    global _usual
    if _usual is None:
        return
    if large:
        gc.freeze()
    gc.set_threshold(*_usual)
    _usual = None


def results_cleared():
    gc.unfreeze()
