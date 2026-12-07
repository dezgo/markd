""""What can I do now?" — pick a task that fits the time you have.

A task takes part only once it is opted in: it has a suggest_category and an
estimate_minutes. Everything else about it (due date, repeats, reminders) is
untouched by this feature.

The rule is deliberately plain so its answers are predictable:
  eligible  open, opted in, in the chosen category, estimate <= the time budget
  order     earliest due first (overdue floats up), undated after dated,
            then oldest task first
The client walks that list for "Something else", so every eligible task is
shown once before any repeats.
"""

from datetime import date, datetime, time

CATEGORIES = ("house", "computerwhiz")
TIME_BUDGETS = (5, 15, 30)
MAX_ESTIMATE = 240


def _due_key(todo):
    # due_at is a UTC instant and due_on a local date. Treating due_on as
    # midnight is close enough to order a handful of chores.
    if todo.due_at is not None:
        return (0, todo.due_at)
    if todo.due_on is not None:
        return (0, datetime.combine(todo.due_on, time.min))
    return (1, datetime.combine(date.max, time.min))


def eligible(todos, category: str, minutes: int):
    """The opted-in open todos that fit, in suggestion order."""
    fits = [t for t in todos
            if not t.done
            and t.suggest_category == category
            and t.estimate_minutes is not None
            and t.estimate_minutes <= minutes]
    return sorted(fits, key=lambda t: (_due_key(t), t.id))


def parse_fields(data: dict):
    """(category, minutes, error) from the keys present in a payload.

    Only keys actually sent are returned (as a dict) so a partial update leaves
    the other one alone.
    """
    out = {}
    if "suggest_category" in data:
        cat = data["suggest_category"] or None
        if cat is not None and cat not in CATEGORIES:
            return None, f"suggest_category must be one of: {', '.join(CATEGORIES)}"
        out["suggest_category"] = cat
    if "estimate_minutes" in data:
        raw = data["estimate_minutes"]
        if raw in (None, ""):
            out["estimate_minutes"] = None
        else:
            try:
                mins = int(raw)
            except (TypeError, ValueError):
                return None, "estimate_minutes must be a whole number"
            if isinstance(raw, bool) or not 1 <= mins <= MAX_ESTIMATE:
                return None, f"estimate_minutes must be between 1 and {MAX_ESTIMATE}"
            out["estimate_minutes"] = mins
    return out, None
