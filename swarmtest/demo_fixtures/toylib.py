"""A small library with no tests, which is what the swarm is pointed at in the demo.

Every function here has at least one branch or comparison, so mutation scoring
has something to break. Nothing here imports anything, which keeps the demo
runs fast and the failures unambiguous.
"""


def paginate(items, page, per_page):
    """Return one page of a list. Pages are 1-based."""
    if page < 1:
        raise ValueError("page must be 1 or greater")
    if per_page < 1:
        raise ValueError("per_page must be 1 or greater")
    start = (page - 1) * per_page
    return list(items[start:start + per_page])


def chunk(items, size):
    """Split a list into consecutive chunks of at most `size` items."""
    if size < 1:
        raise ValueError("size must be 1 or greater")
    items = list(items)
    return [items[i:i + size] for i in range(0, len(items), size)]


def humanize_bytes(n):
    """Format a byte count the way a file manager would."""
    if n < 0:
        raise ValueError("byte count cannot be negative")
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(n)
    index = 0
    while size >= 1024 and index < len(units) - 1:
        size /= 1024
        index += 1
    if index == 0:
        return f"{int(size)} B"
    return f"{size:.1f} {units[index]}"


def parse_duration(text):
    """Turn '1h30m' or '45s' into seconds."""
    total = 0
    number = ""
    seen = False
    for char in text.strip():
        if char.isdigit():
            number += char
            continue
        if char in "hms":
            if not number:
                raise ValueError(f"unit {char!r} has no number in front of it")
            total += int(number) * {"h": 3600, "m": 60, "s": 1}[char]
            number = ""
            seen = True
            continue
        raise ValueError(f"unexpected character {char!r}")
    if number or not seen:
        raise ValueError(f"incomplete duration {text!r}")
    return total


def dedupe(items):
    """Drop duplicates, keeping the first occurrence and the order."""
    seen = set()
    out = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def split_quota(total, parts):
    """Split a total into `parts` whole shares; the first share takes the remainder."""
    if parts < 1:
        raise ValueError("parts must be 1 or greater")
    if total < 0:
        raise ValueError("total cannot be negative")
    share = total // parts
    remainder = total - share * parts
    out = [share] * parts
    out[0] += remainder
    return out


def backoff(attempt, base=0.5, cap=30.0):
    """Exponential backoff in seconds, capped."""
    if attempt < 0:
        raise ValueError("attempt cannot be negative")
    delay = base * (2 ** attempt)
    return min(cap, delay)


def median(numbers):
    """Middle value; the mean of the middle two when the count is even."""
    values = sorted(numbers)
    if not values:
        raise ValueError("median of an empty sequence")
    middle = len(values) // 2
    if len(values) % 2 == 1:
        return values[middle]
    return (values[middle - 1] + values[middle]) / 2


def slugify(text):
    """A URL slug: lowercase, runs of non-alphanumerics become one dash, trimmed."""
    out = []
    previous_dash = False
    for char in text.lower():
        if char.isalnum():
            out.append(char)
            previous_dash = False
        elif not previous_dash:
            out.append("-")
            previous_dash = True
    return "".join(out).strip("-")


def normalize(text):
    """Collapse every run of whitespace to a single space and trim the ends."""
    return " ".join(text.split())


def clamp(value, low, high):
    """Hold a value inside a range."""
    if low > high:
        raise ValueError("low must not be greater than high")
    if value < low:
        return low
    if value > high:
        return high
    return value


def safe_div(a, b):
    """Divide, but refuse to divide by zero instead of returning inf."""
    if b == 0:
        raise ZeroDivisionError("refusing to divide by zero")
    return a / b


def moving_average(numbers, window):
    """Average of each consecutive window of `window` items."""
    if window < 1:
        raise ValueError("window must be 1 or greater")
    values = list(numbers)
    if len(values) < window:
        return []
    return [
        sum(values[i:i + window]) / window
        for i in range(len(values) - window + 1)
    ]
