"""Pure shell command analysis for the Reliquary hook.

This module turns command text into structured data and never touches the
filesystem: no subprocess, no os.path checks, no file reads or writes. Anything
that needs the disk (existing-path checks, git state, glob expansion) lives in
hook.py, which calls into this module first.

Layout, top to bottom:

1. Pattern model: PatternId and PatternMatch.
2. Tokenizer: tolerant, shlex-style word splitting that never raises.
3. Segment splitting: operators, comments, and sh/bash/zsh -c descent.
4. Pattern matching: match_segment for one segment, match_command for a whole
   command text.

cd and -C resolution helpers and the token predicates (section 5) use only the
tokenizer and splitter above.

Matching extracts operands and flags only. Whether an mv destination or a
redirection target exists is decided later by hook.py.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import NamedTuple

__all__ = [
    "PatternId",
    "PatternMatch",
    "CommandMatch",
    "Token",
    "TokenizeResult",
    "SplitResult",
    "tokenize",
    "split_command",
    "split_segments",
    "match_segment",
    "match_command",
    "mentions_pattern_keyword",
    "is_glob",
    "has_dynamic_expansion",
    "is_unresolvable_token",
    "CdToken",
    "SegmentCd",
    "CdResolution",
    "ResolvedTarget",
    "resolve_cd_chain",
    "join_dir",
    "resolve_dirs",
    "resolve_segment_base",
    "resolve_targets",
    "resolve_match_targets",
]

# ---------------------------------------------------------------------------
# 1. Pattern model
# ---------------------------------------------------------------------------


class PatternId(str, Enum):
    """Closed set of destructive command families the hook can protect."""

    GIT_CLEAN = "git_clean"
    GIT_RESET_HARD = "git_reset_hard"
    GIT_CHECKOUT = "git_checkout"
    GIT_RESTORE = "git_restore"
    GIT_STASH_UNTRACKED = "git_stash_untracked"
    RM = "rm"
    MV_OVERWRITE = "mv_overwrite"
    TRUNCATE_REDIRECT = "truncate_redirect"
    FIND_DELETE = "find_delete"


@dataclass(frozen=True)
class PatternMatch:
    """One Pattern_Id matched in one command segment.

    raw_targets holds the operand tokens as written (not resolved against the
    filesystem). Per pattern:

    - git_clean, git_restore, git_stash_untracked: the path operands.
    - git_checkout: the paths after "--", or (".",) for the "git checkout ." form.
    - git_reset_hard: always empty, because the operand of a hard reset is a
      revision, never a path.
    - rm: the operands.
    - mv_overwrite: the destination only. Sources are in `sources`.
    - truncate_redirect: the redirection targets.
    - find_delete: the start paths. Empty means find's implicit ".".

    flags holds the option names, normalized: short option clusters are
    expanded ("-fd" gives "-f" and "-d"), and options that have a long name are
    reported under the long name ("-f" and "--force" both give "--force", "-r",
    "-R" and "--recursive" give "--recursive", "-n" and "--dry-run" give
    "--dry-run" for git clean). Options without a long name stay short ("-x",
    "-X", "-d" for git clean).

    git_dirs holds the raw values of git "-C <dir>" options, in order. argv
    holds the command words (command name first) after redirections and
    wrapper prefixes such as sudo or env are removed, so that hook.py can
    re-read the full find expression. sources holds the mv source operands.
    """

    pattern_id: PatternId
    raw_targets: tuple[str, ...] = ()
    flags: frozenset[str] = field(default_factory=frozenset)
    git_dirs: tuple[str, ...] = ()
    argv: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()


class CommandMatch(NamedTuple):
    """Result of matching a whole command text.

    matches holds every PatternMatch of every segment, in order. pattern_ids
    holds each matched PatternId once, in first-seen order. tokenize_failed is
    True when any part of the text could not be tokenized cleanly. parse_failure
    is True when tokenize_failed is True and the text contains a word that
    begins a supported pattern (git, rm, mv or find), which is the case that
    Requirement 5.7 turns into a NOT_PROTECTED manifest.
    """

    matches: tuple[PatternMatch, ...]
    pattern_ids: tuple[PatternId, ...]
    tokenize_failed: bool
    parse_failure: bool


# ---------------------------------------------------------------------------
# 2. Tokenizer
# ---------------------------------------------------------------------------

_WHITESPACE = " \t\r\n\f\v"

# Redirection operators, longest first so that ">>" wins over ">".
_REDIRECT_OPERATORS = (
    "<<-",
    "&>>",
    "<<<",
    "&>",
    ">>",
    ">|",
    ">&",
    "<<",
    "<&",
    "<>",
    ">",
    "<",
)


class Token(NamedTuple):
    """One shell word or redirection operator.

    text has quotes and escapes removed, like shlex in POSIX mode. quoted is
    True when any part of the word was quoted or escaped. A token whose text is
    an operator such as ">" is a real redirection only when quoted is False.
    """

    text: str
    quoted: bool = False


class TokenizeResult(NamedTuple):
    tokens: tuple[Token, ...]
    parse_failure: bool


def _quote_end(text: str, start: int) -> int | None:
    """Return the index just past the quote that closes text[start], or None.

    text[start] must be a single or double quote character. Inside double
    quotes a backslash escapes the next character, so an escaped quote does not
    close the string.
    """
    quote = text[start]
    n = len(text)
    if quote == "'":
        close = text.find("'", start + 1)
        return None if close < 0 else close + 1
    j = start + 1
    while j < n:
        c = text[j]
        if c == "\\" and j + 1 < n:
            j += 2
        elif c == '"':
            return j + 1
        else:
            j += 1
    return None


def _unquote(inner: str, quote: str) -> str:
    """Remove POSIX escapes from the inside of a quoted string."""
    if quote == "'":
        return inner
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        c = inner[i]
        if c == "\\" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt in '"\\$`':
                out.append(nxt)
                i += 2
                continue
            if nxt == "\n":
                i += 2
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _skip_comment(text: str, i: int) -> int:
    """Return the index of the newline that ends a comment, or len(text)."""
    end = text.find("\n", i)
    return len(text) if end < 0 else end


def _match_operator(text: str, i: int) -> str:
    for op in _REDIRECT_OPERATORS:
        if text.startswith(op, i):
            return op
    return text[i]


def tokenize(text: str) -> TokenizeResult:
    """Split text into shell words and redirection operators. Never raises.

    parse_failure is True for an unbalanced quote or a trailing backslash. The
    tokens are still best effort: an unmatched quote character is kept as a
    literal so that the words after it are not swallowed.
    """
    try:
        return _tokenize(text)
    except Exception:
        return TokenizeResult((), True)


def _tokenize(text: str) -> TokenizeResult:
    if not isinstance(text, str):
        return TokenizeResult((), True)

    tokens: list[Token] = []
    buf: list[str] = []
    in_word = False
    quoted = False
    failure = False
    i = 0
    n = len(text)

    def flush() -> None:
        nonlocal in_word, quoted
        if in_word:
            tokens.append(Token("".join(buf), quoted))
        buf.clear()
        in_word = False
        quoted = False

    while i < n:
        c = text[i]
        if c in _WHITESPACE:
            flush()
            i += 1
        elif c == "\\":
            if i + 1 >= n:
                failure = True
                i += 1
            elif text[i + 1] == "\n":
                i += 2  # line continuation
            else:
                buf.append(text[i + 1])
                in_word = True
                quoted = True
                i += 2
        elif c == "'" or c == '"':
            end = _quote_end(text, i)
            if end is None:
                failure = True
                buf.append(c)
                i += 1
            else:
                buf.append(_unquote(text[i + 1 : end - 1], c))
                i = end
            in_word = True
            quoted = True
        elif c == "#" and not in_word:
            i = _skip_comment(text, i)
        elif c in "<>" or (c == "&" and text.startswith("&>", i)):
            prefix = ""
            if in_word and not quoted and buf:
                joined = "".join(buf)
                if joined.isascii() and joined.isdigit():
                    prefix = joined  # file descriptor such as the 2 in 2>
                    buf.clear()
                    in_word = False
            flush()
            op = _match_operator(text, i)
            tokens.append(Token(prefix + op, False))
            i += len(op)
        else:
            buf.append(c)
            in_word = True
            i += 1
    flush()
    return TokenizeResult(tuple(tokens), failure)


# ---------------------------------------------------------------------------
# 3. Segment splitting
# ---------------------------------------------------------------------------

# Nested "bash -c 'bash -c ...'" deeper than this is kept as one segment and
# reported as a parse failure rather than followed further.
_MAX_WRAPPER_DEPTH = 8

_SHELL_NAMES = frozenset({"sh", "bash", "zsh"})
_ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# Shell options that take a separate argument and so must be skipped when
# looking for -c.
_OPTIONS_WITH_ARGUMENT = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})


class SplitResult(NamedTuple):
    """Result of splitting a command into independent segments.

    parse_failure is True when any part of the command text could not be
    tokenized cleanly (unbalanced quote, stray escape) or when wrapper descent
    hit its depth limit. The segments are still best effort in that case.
    """

    segments: tuple[str, ...]
    parse_failure: bool


def _split_top_level(text: str) -> tuple[list[str], bool]:
    """Split text on ; && || | & and newline outside quotes. No wrapper descent.

    Comments are dropped, line continuations are joined, and redirection forms
    that contain an operator character (2>&1, &>file, >|file, |&) are not
    treated as separators.
    """
    segments, _seps, failure = _split_top_level_ops(text)
    return segments, failure


def _split_top_level_ops(text: str) -> tuple[list[str], list[str], bool]:
    """Like _split_top_level, but also return the separator after each segment.

    seps[i] is the operator that follows segments[i] ("&&", "||", ";", "\\n",
    "&", "|" or "|&"), or "" for the last segment. Empty segments are dropped
    together with their separator, so seps stays aligned with segments.
    """
    segments: list[str] = []
    seps: list[str] = []
    cur: list[str] = []
    failure = False
    i = 0
    n = len(text)

    def flush(sep: str = "") -> None:
        segment = "".join(cur).strip()
        cur.clear()
        if segment:
            segments.append(segment)
            seps.append(sep)

    while i < n:
        c = text[i]
        if c == "\\":
            if i + 1 >= n:
                failure = True
                i += 1
            elif text[i + 1] == "\n":
                i += 2
            else:
                cur.append(text[i : i + 2])
                i += 2
        elif c == "'" or c == '"':
            end = _quote_end(text, i)
            if end is None:
                failure = True
                cur.append(c)  # treat the stray quote as a literal
                i += 1
            else:
                cur.append(text[i:end])
                i = end
        elif c == "#" and (not cur or cur[-1][-1:] in _WHITESPACE):
            i = _skip_comment(text, i)
        elif c == "\n" or c == ";":
            flush(c)
            i += 1
        elif c == "&":
            if text.startswith("&&", i):
                flush("&&")
                i += 2
            elif (cur and cur[-1][-1:] in "<>") or text.startswith("&>", i):
                cur.append(c)  # part of a redirection such as 2>&1 or &>file
                i += 1
            else:
                flush("&")
                i += 1
        elif c == "|":
            if text.startswith("||", i):
                flush("||")
                i += 2
            elif cur and cur[-1][-1:] == ">":
                cur.append(c)  # the >| clobber redirection
                i += 1
            else:
                if text.startswith("|&", i):
                    flush("|&")
                    i += 2
                else:
                    flush("|")
                    i += 1
        else:
            cur.append(c)
            i += 1
    flush()
    return segments, seps, failure


def _is_option_cluster_with_c(text: str) -> bool:
    """True for -c and for short clusters such as -lc or -ec."""
    return (
        len(text) >= 2
        and text[0] == "-"
        and text[1] != "-"
        and text[1:].isalpha()
        and "c" in text[1:]
    )


def _wrapped_script(segment: str) -> tuple[str | None, bool]:
    """If segment is sh, bash or zsh run with -c, return (script, tokenize_failed).

    Returns (None, failed) when the segment is not a -c wrapper. A wrapper with
    no script argument returns an empty script. Leading VAR=value assignments
    and a path prefix on the shell name are accepted.
    """
    result = tokenize(segment)
    words = [t for t in result.tokens]
    k = 0
    while k < len(words) and not words[k].quoted and _ENV_ASSIGNMENT.match(words[k].text):
        k += 1
    if k >= len(words):
        return None, result.parse_failure
    if words[k].text.rsplit("/", 1)[-1] not in _SHELL_NAMES:
        return None, result.parse_failure

    k += 1
    while k < len(words):
        word = words[k]
        text = word.text
        if word.quoted or not text.startswith(("-", "+")):
            return None, result.parse_failure  # a script file, not -c
        if text == "--":
            return None, result.parse_failure
        if _is_option_cluster_with_c(text):
            if k + 1 < len(words):
                return words[k + 1].text, result.parse_failure
            return "", result.parse_failure
        k += 2 if text in _OPTIONS_WITH_ARGUMENT else 1
    return None, result.parse_failure


def _split(text: str, depth: int) -> tuple[list[str], bool]:
    top, failure = _split_top_level(text)
    out: list[str] = []
    for segment in top:
        script, segment_failed = _wrapped_script(segment)
        if script is None:
            out.append(segment)
            failure = failure or segment_failed
        elif depth >= _MAX_WRAPPER_DEPTH:
            out.append(segment)
            failure = True
        else:
            inner, inner_failed = _split(script, depth + 1)
            out.extend(inner)
            failure = failure or inner_failed
    return out, failure


def split_command(command: str) -> SplitResult:
    """Split a command into segments and report whether parsing was clean.

    Segments are separated by ;, &&, ||, |, & and newline outside quotes. A
    segment that runs sh, bash or zsh with -c is replaced by the segments of
    its script argument, recursively. Never raises.
    """
    if not isinstance(command, str):
        return SplitResult((), True)
    try:
        segments, failure = _split(command, 0)
        return SplitResult(tuple(segments), failure)
    except Exception:
        stripped = command.strip()
        return SplitResult((stripped,) if stripped else (), True)


def split_segments(command: str) -> list[str]:
    """Return the independent command segments of command. Never raises.

    Use split_command when the parse_failure flag is needed.
    """
    return list(split_command(command).segments)


# ---------------------------------------------------------------------------
# 4. Pattern matching
# ---------------------------------------------------------------------------

_REDIRECT_TOKEN = re.compile(r"[0-9]*(?:<<-|&>>|<<<|&>|>>|>\||>&|<<|<&|<>|>|<)")
_TRUNCATING_OPERATORS = frozenset({">", ">|", "&>"})

# Words that may precede the real command in a segment.
_GROUPING_WORDS = frozenset(
    {"{", "(", "!", "then", "do", "else", "elif", "if", "while", "until"}
)
# Prefix commands that run another command: name -> options that take an
# argument in a separate word.
_PREFIX_COMMANDS: dict[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-h", "-p", "-C", "-T", "-r", "-t", "-U", "-D", "-R"}),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "-C", "-S"}),
    "command": frozenset(),
    "builtin": frozenset(),
    "exec": frozenset({"-a"}),
    "nohup": frozenset(),
    "nice": frozenset({"-n"}),
    "time": frozenset({"-f", "-o"}),
    "xargs": frozenset({"-I", "-n", "-P", "-d", "-E", "-L", "-s", "-a", "-J"}),
}

# Words that begin a supported pattern, used by the Requirement 5.7 check.
_PATTERN_KEYWORDS = frozenset({"git", "rm", "mv", "find"})
_KEYWORD_SPLIT = re.compile(r"[\s;&|()<>'\"`\\{}]+")

# find primaries that consume the next word, so that a following "-delete" is
# an argument and not the action.
_FIND_ONE_ARG_PRIMARIES = frozenset(
    {
        "-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename",
        "-regex", "-iregex", "-lname", "-ilname", "-type", "-xtype", "-user",
        "-group", "-perm", "-size", "-newer", "-mtime", "-atime", "-ctime",
        "-mmin", "-amin", "-cmin", "-links", "-inum", "-samefile", "-fstype",
        "-uid", "-gid", "-context", "-printf", "-fprint", "-fprint0", "-fls",
        "-maxdepth", "-mindepth", "-newerXY", "-regextype",
    }
)  # fmt: skip
_FIND_EXEC_PRIMARIES = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_EXPRESSION_START = frozenset({"(", ")", "!", ","})


class _Options(NamedTuple):
    """Parsed command arguments.

    flags are normalized option names, values maps an option that took an
    argument to the last argument seen, operands are the words before "--" and
    after_dd the words after it.
    """

    flags: frozenset[str]
    values: dict[str, str]
    operands: tuple[str, ...]
    after_dd: tuple[str, ...]
    has_dd: bool


def _parse_options(
    args: Sequence[str],
    short_arg: frozenset[str] = frozenset(),
    long_arg: frozenset[str] = frozenset(),
    aliases: dict[str, str] | None = None,
) -> _Options:
    """Split args into options and operands, GNU style (options may follow operands).

    Short clusters are expanded. short_arg lists short option letters that take
    an argument (glued or in the next word), long_arg lists long option names,
    without dashes, that take an argument in the next word when no "=" is used.
    """
    amap = aliases or {}
    flags: set[str] = set()
    values: dict[str, str] = {}
    operands: list[str] = []
    after: list[str] = []
    has_dd = False
    i = 0
    n = len(args)
    while i < n:
        word = args[i]
        i += 1
        if has_dd:
            after.append(word)
        elif word == "--":
            has_dd = True
        elif word.startswith("--"):
            name, eq, value = word.partition("=")
            key = amap.get(name, name)
            flags.add(key)
            if eq:
                values[key] = value
            elif name[2:] in long_arg and i < n:
                values[key] = args[i]
                i += 1
        elif word.startswith("-") and len(word) > 1:
            j = 1
            while j < len(word):
                letter = word[j]
                key = amap.get("-" + letter, "-" + letter)
                flags.add(key)
                if letter in short_arg:
                    rest = word[j + 1 :]
                    if rest:
                        values[key] = rest
                    elif i < n:
                        values[key] = args[i]
                        i += 1
                    break
                j += 1
        else:
            operands.append(word)
    return _Options(frozenset(flags), values, tuple(operands), tuple(after), has_dd)


def mentions_pattern_keyword(text: str) -> bool:
    """True when text holds a word that begins a supported pattern.

    The words are git, rm, mv and find, with or without a path prefix. The scan
    works on the raw text and splits on quotes and operators, so it still finds
    a keyword in text that the tokenizer could not parse. Never raises.
    """
    if not isinstance(text, str):
        return False
    try:
        for part in _KEYWORD_SPLIT.split(text):
            if part.rsplit("/", 1)[-1] in _PATTERN_KEYWORDS:
                return True
    except Exception:
        return False
    return False


class _Redirection(NamedTuple):
    operator: str  # without the file descriptor prefix
    target: str | None


def _split_redirections(
    tokens: Sequence[Token],
) -> tuple[list[Token], list[_Redirection]]:
    """Separate command words from redirections and their target words."""

    def is_operator(tok: Token) -> bool:
        return not tok.quoted and _REDIRECT_TOKEN.fullmatch(tok.text) is not None

    words: list[Token] = []
    redirs: list[_Redirection] = []
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        i += 1
        if not is_operator(tok):
            words.append(tok)
            continue
        operator = tok.text.lstrip("0123456789")
        target: str | None = None
        if i < n and not is_operator(tokens[i]):
            target = tokens[i].text
            i += 1
        redirs.append(_Redirection(operator, target))
    return words, redirs


def _strip_grouping(words: list[Token]) -> list[Token]:
    """Drop leading keywords and parentheses and one trailing closing parenthesis."""
    out = list(words)
    while out and not out[0].quoted and out[0].text in _GROUPING_WORDS:
        out.pop(0)
    if out and not out[0].quoted and out[0].text.startswith("("):
        stripped = out[0].text.lstrip("(")
        if stripped:
            out[0] = Token(stripped, False)
        else:
            out.pop(0)
    if out and not out[-1].quoted:
        text = out[-1].text
        while text.endswith(")") and text.count(")") > text.count("("):
            text = text[:-1]
        if text != out[-1].text:
            if text:
                out[-1] = Token(text, False)
            else:
                out.pop()
    return out


def _command_index(words: Sequence[Token]) -> int | None:
    """Index of the real command word, after assignments and prefix commands."""
    k = 0
    n = len(words)
    while True:
        while k < n and not words[k].quoted and _ENV_ASSIGNMENT.match(words[k].text):
            k += 1
        if k >= n:
            return None
        name = words[k].text.rsplit("/", 1)[-1]
        if name not in _PREFIX_COMMANDS:
            return k
        arg_options = _PREFIX_COMMANDS[name]
        k += 1
        while k < n and words[k].text.startswith("-") and len(words[k].text) > 1:
            text = words[k].text
            if name == "command" and text in ("-v", "-V"):
                return None  # a lookup, not an execution
            k += 1
            if text == "--":
                break
            if text in arg_options:
                k += 1


def _match_git(argv: tuple[str, ...]) -> PatternMatch | None:
    args = argv[1:]
    git_dirs: list[str] = []
    skip_with_arg = {"-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
    i = 0
    n = len(args)
    while i < n and args[i].startswith("-") and args[i] != "--":
        word = args[i]
        i += 1
        if word == "-C":
            if i < n:
                git_dirs.append(args[i])
                i += 1
        elif word in skip_with_arg:
            i += 1
    if i >= n:
        return None
    sub = args[i]
    rest = args[i + 1 :]
    dirs = tuple(git_dirs)

    if sub == "clean":
        opts = _parse_options(
            rest,
            short_arg=frozenset("e"),
            long_arg=frozenset({"exclude"}),
            aliases={"-f": "--force", "-n": "--dry-run"},
        )
        if "--force" in opts.flags and "--dry-run" not in opts.flags:
            return PatternMatch(
                PatternId.GIT_CLEAN, opts.operands + opts.after_dd, opts.flags, dirs, argv
            )
        return None

    if sub == "reset":
        opts = _parse_options(rest, long_arg=frozenset({"pathspec-from-file"}))
        if "--hard" in opts.flags:
            return PatternMatch(PatternId.GIT_RESET_HARD, (), opts.flags, dirs, argv)
        return None

    if sub == "checkout":
        opts = _parse_options(
            rest,
            short_arg=frozenset("bB"),
            long_arg=frozenset({"conflict", "orphan", "pathspec-from-file"}),
        )
        if opts.has_dd and opts.after_dd:
            return PatternMatch(PatternId.GIT_CHECKOUT, opts.after_dd, opts.flags, dirs, argv)
        if "." in opts.operands:
            return PatternMatch(PatternId.GIT_CHECKOUT, (".",), opts.flags, dirs, argv)
        return None

    if sub == "restore":
        opts = _parse_options(
            rest,
            short_arg=frozenset("s"),
            long_arg=frozenset({"source", "pathspec-from-file"}),
            aliases={"-S": "--staged", "-W": "--worktree", "-s": "--source"},
        )
        targets_worktree = "--worktree" in opts.flags or "--staged" not in opts.flags
        paths = opts.operands + opts.after_dd
        if targets_worktree and (paths or "--pathspec-from-file" in opts.flags):
            return PatternMatch(PatternId.GIT_RESTORE, paths, opts.flags, dirs, argv)
        return None

    if sub == "stash":
        opts = _parse_options(
            rest,
            short_arg=frozenset("m"),
            long_arg=frozenset({"message", "pathspec-from-file"}),
            aliases={"-u": "--include-untracked", "-m": "--message"},
        )
        if "--include-untracked" not in opts.flags:
            return None
        action = opts.operands[0] if opts.operands else None
        if action is None:
            paths = opts.after_dd
        elif action == "push":
            paths = opts.operands[1:] + opts.after_dd
        elif action == "save":
            paths = ()  # the operands of save are a message, not paths
        else:
            return None  # pop, apply, show, list and so on
        return PatternMatch(PatternId.GIT_STASH_UNTRACKED, paths, opts.flags, dirs, argv)

    return None


def _match_mv(argv: tuple[str, ...]) -> PatternMatch | None:
    opts = _parse_options(
        argv[1:],
        short_arg=frozenset("tS"),
        long_arg=frozenset({"target-directory", "suffix"}),
        aliases={"-t": "--target-directory", "-S": "--suffix", "-n": "--no-clobber"},
    )
    operands = opts.operands + opts.after_dd
    if "--target-directory" in opts.flags:
        destination = opts.values.get("--target-directory")
        if not destination or not operands:
            return None
        sources = operands
    else:
        if len(operands) < 2:
            return None
        destination = operands[-1]
        sources = operands[:-1]
    return PatternMatch(
        PatternId.MV_OVERWRITE, (destination,), opts.flags, (), argv, sources
    )


def _match_find(argv: tuple[str, ...]) -> PatternMatch | None:
    args = argv[1:]
    i = 0
    n = len(args)
    while i < n and (args[i] in ("-H", "-L", "-P") or args[i].startswith(("-D", "-O"))):
        i += 1
    start = i
    while i < n and not (
        (args[i].startswith("-") and len(args[i]) > 1) or args[i] in _FIND_EXPRESSION_START
    ):
        i += 1
    paths = tuple(args[start:i])
    found = False
    while i < n:
        word = args[i]
        i += 1
        if word == "-delete":
            found = True
        elif word in _FIND_ONE_ARG_PRIMARIES:
            i += 1
        elif word in _FIND_EXEC_PRIMARIES:
            while i < n and args[i] not in (";", "+"):
                i += 1
            i += 1
    if not found:
        return None
    return PatternMatch(PatternId.FIND_DELETE, paths, frozenset({"-delete"}), (), argv)


def _match_rm(argv: tuple[str, ...]) -> PatternMatch:
    opts = _parse_options(
        argv[1:], aliases={"-r": "--recursive", "-R": "--recursive", "-f": "--force"}
    )
    return PatternMatch(PatternId.RM, opts.operands + opts.after_dd, opts.flags, (), argv)


def _match_redirects(redirs: Sequence[_Redirection]) -> PatternMatch | None:
    targets: list[str] = []
    operators: set[str] = set()
    for redir in redirs:
        target = redir.target
        if target is None:
            continue
        if redir.operator in _TRUNCATING_OPERATORS:
            pass
        elif redir.operator == ">&":
            # ">&2" and ">&-" duplicate or close a descriptor. ">&file" truncates.
            if target == "-" or target.isascii() and target.isdigit():
                continue
        else:
            continue  # ">>", "<", "<<", "<>" and the rest never truncate
        if target.startswith("/dev/"):
            continue  # /dev/null and friends are not regular files
        targets.append(target)
        operators.add(redir.operator)
    if not targets:
        return None
    return PatternMatch(
        PatternId.TRUNCATE_REDIRECT, tuple(targets), frozenset(operators)
    )


def _match_segment(segment: str) -> list[PatternMatch]:
    if not isinstance(segment, str):
        return []
    tokens = tokenize(segment).tokens
    words, redirs = _split_redirections(tokens)
    words = _strip_grouping(words)
    matches: list[PatternMatch] = []

    index = _command_index(words)
    if index is not None:
        argv = tuple(w.text for w in words[index:])
        name = argv[0].rsplit("/", 1)[-1]
        found: PatternMatch | None = None
        if name == "git":
            found = _match_git(argv)
        elif name == "rm":
            found = _match_rm(argv)
        elif name == "mv":
            found = _match_mv(argv)
        elif name == "find":
            found = _match_find(argv)
        if found is not None:
            matches.append(found)

    redirect_match = _match_redirects(redirs)
    if redirect_match is not None:
        matches.append(redirect_match)
    return matches


def match_segment(segment: str) -> list[PatternMatch]:
    """Return the PatternMatch of every Pattern_Id that one segment matches.

    The segment is one element of split_segments. A segment can match more than
    one Pattern_Id (for example "rm x > log"). Pure text analysis: operands are
    returned as written and nothing is checked on disk. Never raises.
    """
    try:
        return _match_segment(segment)
    except Exception:
        return []


def match_command(command: str) -> CommandMatch:
    """Match a whole command text against every Pattern_Id. Never raises.

    The command is split with split_command, so compound commands and
    sh, bash or zsh -c wrappers are covered. Each Pattern_Id appears once in
    pattern_ids however many segments match it.

    Requirement 5.7: when the text could not be tokenized and it contains a word
    that begins a supported pattern, parse_failure is True, whether or not a
    segment matched. A text that fails to tokenize and holds no such word has
    parse_failure False (tokenize_failed still reports the tokenizer result).
    """
    try:
        split = split_command(command)
        matches: list[PatternMatch] = []
        for segment in split.segments:
            matches.extend(match_segment(segment))
        ids: list[PatternId] = []
        for match in matches:
            if match.pattern_id not in ids:
                ids.append(match.pattern_id)
        return CommandMatch(
            tuple(matches),
            tuple(ids),
            split.parse_failure,
            split.parse_failure and mentions_pattern_keyword(command),
        )
    except Exception:
        return CommandMatch((), (), True, mentions_pattern_keyword(command))


# ---------------------------------------------------------------------------
# 5. cd and -C resolution, token predicates
# ---------------------------------------------------------------------------
#
# Everything here works on strings only. Whether a directory exists, what a
# glob matches and what a variable holds are decided by hook.py. This section
# answers the pure questions: which cd segments does a command contain, which
# of them can be resolved from the text alone, and which directory does each
# later segment run in.

_DYNAMIC_VARIABLE = re.compile(r"\$(?:[A-Za-z_0-9{(@*#?!$-])")
_BRACE_EXPANSION = re.compile(r"\{[^{}]*(?:,|\.\.)[^{}]*\}")
_GLOB_CHARACTERS = re.compile(r"[*?]|\[.+?\]")
_CD_OPTION_CLUSTER = re.compile(r"-[LPe@]+")


def is_glob(token: str) -> bool:
    """True when token holds a glob pattern: *, ? or a [...] character class.

    The tokenizer has already removed quotes and escapes, so this looks at the
    word text only. Never raises.
    """
    if not isinstance(token, str):
        return False
    return _GLOB_CHARACTERS.search(token) is not None


def has_dynamic_expansion(token: str) -> bool:
    """True when token holds a shell expansion whose value cannot be known.

    That is a variable reference ($HOME, ${x}, $1, $?), a command substitution
    ($(...) or backticks), an arithmetic expansion, or a brace expansion
    ({a,b} or {1..3}). Globs are not included, because a glob is expanded
    against the filesystem by hook.py. Quoting is not considered: text that the
    tokenizer unquoted is still reported, which errs on the side of calling a
    target unresolvable and never on the side of capturing the wrong file.
    """
    if not isinstance(token, str):
        return True
    return (
        _DYNAMIC_VARIABLE.search(token) is not None
        or "`" in token
        or _BRACE_EXPANSION.search(token) is not None
    )


def is_unresolvable_token(token: str | None) -> bool:
    """True when a directory or target token cannot be resolved from text alone.

    This is the one rule shared by Leading_Cd tokens, non-leading cd tokens and
    Explicit_Target tokens. A token is unresolvable when it is missing or
    empty, holds a variable reference or command substitution (see
    has_dynamic_expansion), or holds a glob (see is_glob). The cd operand "-"
    is also unresolvable, but that is a rule about cd and is applied by
    resolve_cd_chain, because "-" is an ordinary file name for rm and mv.

    A leading "~" is not treated as unresolvable: it names the home directory
    and hook.py expands it.
    """
    if not isinstance(token, str) or token == "":
        return True
    return has_dynamic_expansion(token) or is_glob(token)


class CdToken(NamedTuple):
    """The directory operand of one cd segment.

    segment_index is the position of the cd segment in split_command(command)
    .segments. token is the operand as written, or "" when cd had none.
    resolvable is False for an empty operand, the operand "-", and any token
    that is_unresolvable_token reports.
    """

    segment_index: int
    token: str
    resolvable: bool


class SegmentCd(NamedTuple):
    """The non-leading cd segments that are in effect for one segment.

    cds holds them in execution order. A cd inside an sh, bash or zsh -c script
    only affects the later segments of that same script, and a cd outside a
    script affects the script segments that follow it. unresolvable is True
    when any token in cds is unresolvable, which means relative targets of the
    segment cannot be resolved (Requirement 5.8).
    """

    segment_index: int
    cds: tuple[CdToken, ...]
    unresolvable: bool


class CdResolution(NamedTuple):
    """Result of resolve_cd_chain.

    leading holds the Leading_Cd tokens in order: cd segments at the start of
    the command text, each joined to the next segment by &&. non_leading holds
    every other cd token. segments has one SegmentCd for every segment of the
    command, in split_command order. parse_failure matches split_command.
    """

    leading: tuple[CdToken, ...]
    non_leading: tuple[CdToken, ...]
    segments: tuple[SegmentCd, ...]
    parse_failure: bool


class _FlatSegment(NamedTuple):
    text: str
    sep: str  # operator after the segment, "" for the last one
    scope: tuple[int, ...]  # path of -c wrappers the segment sits in


def _split_ops(text: str, depth: int, scope: tuple[int, ...]) -> tuple[list[_FlatSegment], bool]:
    """Same segments and order as _split, with separators and wrapper scope."""
    top, seps, failure = _split_top_level_ops(text)
    out: list[_FlatSegment] = []
    for pos, segment in enumerate(top):
        script, segment_failed = _wrapped_script(segment)
        if script is None:
            out.append(_FlatSegment(segment, seps[pos], scope))
            failure = failure or segment_failed
        elif depth >= _MAX_WRAPPER_DEPTH:
            out.append(_FlatSegment(segment, seps[pos], scope))
            failure = True
        else:
            inner, inner_failed = _split_ops(script, depth + 1, scope + (pos,))
            out.extend(inner)
            failure = failure or inner_failed
    return out, failure


def _parse_cd(segment: str) -> str | None:
    """Return the operand of a cd segment ("" for none), or None if not a cd.

    Accepts the options -L, -P, -e and -@ (alone or clustered) and "--" before
    the operand. Redirections and grouping such as "(cd dir" are ignored.
    """
    words, _redirs = _split_redirections(tokenize(segment).tokens)
    words = _strip_grouping(words)
    if not words or words[0].text != "cd":
        return None
    args = words[1:]
    k = 0
    while k < len(args):
        word = args[k]
        if word.text == "--" and not word.quoted:
            k += 1
            break
        if not word.quoted and _CD_OPTION_CLUSTER.fullmatch(word.text):
            k += 1
            continue
        break
    return args[k].text if k < len(args) else ""


def _cd_token(index: int, operand: str) -> CdToken:
    resolvable = operand != "-" and not is_unresolvable_token(operand)
    return CdToken(index, operand, resolvable)


def resolve_cd_chain(command: str) -> CdResolution:
    """Find the cd segments of a command and classify each directory token.

    Pure text analysis, no filesystem access. Leading_Cd segments are the cd
    segments at the start of the command text (outside any -c wrapper), each
    joined to the following segment by "&&". Every other cd is non-leading.
    Each token is marked resolvable unless it holds a variable reference, a
    command substitution or a glob, is empty (cd with no operand), or is "-".
    The per-segment view in `segments` says which non-leading cds apply to
    which segment, so hook.py can resolve relative targets against them.
    Never raises.
    """
    try:
        return _resolve_cd_chain(command)
    except Exception:
        return CdResolution((), (), (), True)


def _resolve_cd_chain(command: str) -> CdResolution:
    if not isinstance(command, str):
        return CdResolution((), (), (), True)
    flat, failure = _split_ops(command, 0, ())
    operands = [_parse_cd(seg.text) for seg in flat]

    leading: list[CdToken] = []
    k = 0
    while (
        k + 1 < len(flat)
        and operands[k] is not None
        and flat[k].scope == ()
        and flat[k].sep == "&&"
    ):
        leading.append(_cd_token(k, operands[k] or ""))
        k += 1

    non_leading: list[CdToken] = []
    active: list[tuple[tuple[int, ...], CdToken]] = []
    contexts: list[SegmentCd] = []
    for index, seg in enumerate(flat):
        in_effect = tuple(
            token
            for scope, token in active
            if seg.scope[: len(scope)] == scope
        )
        contexts.append(
            SegmentCd(index, in_effect, any(not t.resolvable for t in in_effect))
        )
        operand = operands[index]
        if operand is not None and index >= k:
            token = _cd_token(index, operand)
            non_leading.append(token)
            active.append((seg.scope, token))
    return CdResolution(tuple(leading), tuple(non_leading), tuple(contexts), failure)


def join_dir(base: str, path: str) -> str:
    """Join path onto base lexically. No normalization, no filesystem access.

    An absolute path, or one that starts with "~", is returned as written, and
    so is path when base is empty. An empty path gives base. ".." components
    are kept, because collapsing them without looking at symlinks can name a
    different directory than the shell would.
    """
    if not path:
        return base
    if not base or path.startswith(("/", "~")):
        return path
    return base + path if base.endswith("/") else base + "/" + path


def resolve_dirs(base: str | None, dirs: Sequence[str]) -> str | None:
    """Apply directory tokens in order, each relative to the previous result.

    Used for a chain of non-leading cd tokens and for git "-C" options (git
    resolves each -C against the one before it). Returns None when any token is
    unresolvable (is_unresolvable_token), or when a relative token meets an
    unknown base (None). With no tokens it returns base unchanged.
    """
    current = base
    for directory in dirs:
        if is_unresolvable_token(directory) or directory == "-":
            return None
        if directory.startswith(("/", "~")):
            current = directory
        elif current is None:
            return None
        else:
            current = join_dir(current, directory)
    return current


def resolve_segment_base(base: str | None, segment: SegmentCd) -> str | None:
    """Directory a segment runs in, after the non-leading cds that precede it.

    base is the Effective_Cwd (the Base_Cwd with Leading_Cd applied). Returns
    None when any applicable cd is unresolvable (Requirement 5.4 and 5.8).
    """
    return resolve_dirs(base, [t.token for t in segment.cds])


class ResolvedTarget(NamedTuple):
    """One Explicit_Target resolved against a directory.

    raw is the token as written. path is the lexical join of raw onto the
    directory, or None when the target cannot be resolved (it holds a variable
    reference, command substitution or brace expansion, or it is relative and
    the directory is unknown). glob is True when raw holds a glob pattern: path
    then still holds the pattern, joined onto the directory, for hook.py to
    expand against the filesystem.
    """

    raw: str
    path: str | None
    glob: bool


def resolve_targets(base: str | None, targets: Sequence[str]) -> tuple[ResolvedTarget, ...]:
    """Resolve target tokens against base. Pure string work, never raises."""
    out: list[ResolvedTarget] = []
    for raw in targets:
        glob = is_glob(raw)
        path: str | None
        if has_dynamic_expansion(raw):
            path = None
        elif raw.startswith(("/", "~")):
            path = raw
        elif base is None:
            path = None
        else:
            path = join_dir(base, raw)
        out.append(ResolvedTarget(raw, path, glob))
    return tuple(out)


def resolve_match_targets(
    match: PatternMatch, base: str | None
) -> tuple[ResolvedTarget, ...]:
    """Resolve the raw_targets of a PatternMatch for the directory it runs in.

    base is the directory of the segment: the Effective_Cwd, or the result of
    resolve_segment_base when non-leading cds precede the segment. For a git
    match the "-C" options in match.git_dirs are applied on top of base, an
    empty -C value being ignored as git does. If a -C directory is
    unresolvable, every relative target is unresolvable (path None).
    """
    try:
        git_dirs = [d for d in match.git_dirs if d != ""]
        directory = resolve_dirs(base, git_dirs)
        return resolve_targets(directory, match.raw_targets)
    except Exception:
        return tuple(ResolvedTarget(t, None, False) for t in match.raw_targets)
