"""The four time blocks Oasis plans in."""

BLOCKS = {"9-12": (9, 12), "12-4": (12, 16), "4-7": (16, 19), "7-9": (19, 21)}


def open_blocks(hours):
    """Blocks a site is open for in full. ('11:00', '19:00') -> ['12-4', '4-7'].

    Conservative: closed for any part of a block means unavailable for all of it.
    """
    if hours is None:
        return []
    start, end = (int(t[:2]) + int(t[3:]) / 60 for t in hours)
    return [name for name, (a, b) in BLOCKS.items() if start <= a and b <= end]
