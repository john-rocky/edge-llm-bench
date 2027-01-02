"""File identity for grouping and representative selection."""


class Files:
    def __init__(self, lists, launches):
        # A primary mark wins over an alias. An ambiguous alias names no file.
        by_mark = {}
        files = lists.get("files", {}).values()
        for line in files:
            if mark := line.get("mark"):
                by_mark.setdefault(mark,line)
        for line in files:
            for alias in line.get("also") or ():
                other = by_mark.setdefault(alias,line)
                if other and other is not line and other.get("mark") != alias:
                    by_mark[alias] = None
        self.lookup = by_mark.get

    def group(self, f):
        # A name or a revision alone does not tell the content.
        mark = f.get("mark")
        if mark and mark.startswith(("name:", "rev:")):
            return mark
        return (self.lookup(mark) or {}).get("mark") or mark

    def variant(self, f):
        return self.group(f) or f.get("name")
