"""The one text of a command, worked out from the words of the rule and not by the program that wrote it into the table.
What only one computer has goes out of it: the name of a person's folder, the way to a copy of this tool, and the long name of a Mac's folder for passing files."""
import re

# Where the folders of persons lie: on a Mac or on Linux, on Windows, and on Windows as Linux sees it.
FOLDERS = re.compile(r"(?:[A-Za-z]:|/mnt/[a-z])?/(?:Users|home)/|[A-Za-z]:\\Users\\")
TOOL = re.compile(r"edge-llm-bench(-.*)?", re.S)         # a copy of this tool, whatever a person adds to its name
PASSING = re.compile(r"(?<![\w.~-])(?:/private)?/var/folders/[^/\s]+/[^/\s]+/T(?![\w.-])")


def end_of_name(text, start, slash, whole):
    """The place behind the name of a person that begins at start, or start itself where there is none."""
    if not whole:
        return next((i for i in range(start, len(text)) if text[i].isspace() or text[i] in "\\\"'" + slash), len(text))
    end = text.find(slash, start)
    return start if end < 0 or slash == "/" and "\\" in text[start:end] else end



def shortened(text, whole):
    """The folder of a person as ~. whole: only a path that begins the text or stands behind =, and its name may hold blanks.
    Else every path but one inside another path, and a name ends at a slash, a blank or a quotation mark."""
    text = PASSING.sub("$TMPDIR", text)
    said, at = [], 0
    while at < len(text):
        before, found = text[at - 1] if at else "", FOLDERS.match(text, at)
        if found and (before in ("", "=") if whole else not re.match(r"[\w.~-]", before)):
            end = end_of_name(text, found.end(), found[0][-1], whole)
            if end > found.end():
                said.append("~")
                at = end
                continue
        said.append(text[at])
        at += 1
    return "".join(said)


def from_the_tool(text, whole):
    """A way that leads from a person's folder through a copy of the tool begins behind the copy, where a command starts: `.` for the copy itself.
    whole: as above; else a way ends at a blank or a quotation mark."""
    said, at = [], 0
    for way in re.finditer(r"(?:^|(?<==))~[/\\]" if whole else r"(?<![\w.~-])~[/\\]", text):
        end = len(text) if whole else next((i for i in range(way.end(), len(text)) if text[i].isspace() or text[i] in "\"'"), len(text))
        names = text[way.end():end].split(way[0][-1])
        copy = next((i for i, name in enumerate(names) if TOOL.fullmatch(name)), None)
        if copy is not None and way.start() >= at:
            said += [text[at:way.start()], way[0][-1].join(names[copy + 1:]) or "."]
            at = end
    return "".join(said) + text[at:]


def told(text, whole):
    return from_the_tool(shortened(text, whole), whole)


def one_text(command):
    """An old record holds one text: only the folders are shortened. Of a list every argument is shortened, then one that is empty or
    holds a blank or a quotation mark stands between quotation marks, with a line break as \\n; one blank parts them."""
    if isinstance(command, str):
        return told(command, False)
    said = []
    for argument in map(str, command):
        argument = told(told(argument, True), False)
        if not argument or any(c.isspace() or c == '"' for c in argument):
            lines = argument.replace('"', '\\"').replace("\r\n", "\n").replace("\r", "\n").split("\n")
            argument = '"' + "\\n".join(lines) + '"'
        said.append(argument)
    return " ".join(said)
