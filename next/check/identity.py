"""File identity for grouping and representative selection."""


class Files:
    def __init__(self, lists, launches):
        self.lookup = getattr(lists, "file_of", None)
        if self.lookup is None:
            by_mark = {mark:line for line in lists.get("files", {}).values()
                       for mark in [line.get("mark"), *(line.get("also") or [])] if mark}
            self.lookup = by_mark.get

    def group(self, f):
        # A name or a revision alone does not tell the content.
        mark = f.get("mark")
        if mark and mark.startswith(("name:", "rev:")):
            return mark
        return (self.lookup(mark) or {}).get("mark") or mark

    def variant(self, f):
        return self.group(f) or f.get("name")
