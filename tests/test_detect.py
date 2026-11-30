"""Tests for reliquary.detect, the pure command analysis module.

Layout:

- Section A: example-based unit tests (task 2.4). Plain pytest, no filesystem
  and no Hypothesis. Every command text is synthetic.
- Section B: property tests (tasks 2.5 to 2.12). Each later task appends its
  test below the marker at the end of this file and carries a comment of the
  form "# Feature: reliquary-core, Property N: <title>".

detect.py is pure, so nothing here needs RELIQUARY_HOME, a temp directory or
git.
"""

from __future__ import annotations

import pytest

from reliquary.detect import (
    CdToken,
    PatternId,
    ResolvedTarget,
    has_dynamic_expansion,
    is_glob,
    is_unresolvable_token,
    join_dir,
    match_command,
    match_segment,
    mentions_pattern_keyword,
    resolve_cd_chain,
    resolve_dirs,
    resolve_match_targets,
    resolve_segment_base,
    resolve_targets,
    split_command,
    split_segments,
    tokenize,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def ids(command: str) -> tuple[PatternId, ...]:
    """Pattern_Ids matched by a whole command text, first-seen order."""
    return match_command(command).pattern_ids


def only(segment: str):
    """The single PatternMatch of a segment, failing if there is not exactly one."""
    found = match_segment(segment)
    assert len(found) == 1, f"expected exactly one match for {segment!r}, got {found!r}"
    return found[0]


# ===========================================================================
# Section A: example-based unit tests
# ===========================================================================


class TestGitClean:
    """Requirement 4.1 and 4.2."""

    @pytest.mark.parametrize(
        "segment",
        [
            "git clean -f",
            "git clean --force",
            "git clean -fd",
            "git clean -fx",
            "git clean -fdx",
            "git clean -df",
            "git clean -f -d",
            "git clean -f -- build",
            "git -c core.quotepath=off clean -fd",
        ],
    )
    def test_force_matches(self, segment):
        assert only(segment).pattern_id is PatternId.GIT_CLEAN

    @pytest.mark.parametrize(
        "segment",
        [
            "git clean -n",
            "git clean --dry-run",
            "git clean -nfd",
            "git clean -fdn",
            "git clean -f --dry-run",
            "git clean -fd -n",
        ],
    )
    def test_dry_run_matches_nothing(self, segment):
        assert match_segment(segment) == []
        assert match_command(segment).pattern_ids == ()

    @pytest.mark.parametrize("segment", ["git clean", "git clean -d", "git clean -x"])
    def test_without_force_matches_nothing(self, segment):
        assert match_segment(segment) == []

    def test_flags_are_normalized(self):
        match = only("git clean -fdx")
        assert match.flags == frozenset({"--force", "-d", "-x"})

    def test_path_operands_become_raw_targets(self):
        assert only("git clean -fd build out/tmp").raw_targets == ("build", "out/tmp")


class TestGitResetHard:
    @pytest.mark.parametrize(
        "segment",
        ["git reset --hard", "git reset --hard HEAD~1", "git reset HEAD --hard"],
    )
    def test_hard_matches(self, segment):
        match = only(segment)
        assert match.pattern_id is PatternId.GIT_RESET_HARD
        assert match.raw_targets == ()

    @pytest.mark.parametrize(
        "segment",
        ["git reset", "git reset --soft HEAD~1", "git reset --mixed", "git reset HEAD file.txt"],
    )
    def test_other_resets_match_nothing(self, segment):
        assert match_segment(segment) == []


class TestGitCheckout:
    @pytest.mark.parametrize(
        ("segment", "targets"),
        [
            ("git checkout -- a.txt b.txt", ("a.txt", "b.txt")),
            ("git checkout HEAD -- a.txt", ("a.txt",)),
            ("git checkout .", (".",)),
            ("git checkout -- .", (".",)),
        ],
    )
    def test_work_tree_checkout_matches(self, segment, targets):
        match = only(segment)
        assert match.pattern_id is PatternId.GIT_CHECKOUT
        assert match.raw_targets == targets

    @pytest.mark.parametrize(
        "segment",
        ["git checkout main", "git checkout -b feature", "git checkout", "git checkout v1.0"],
    )
    def test_branch_switch_matches_nothing(self, segment):
        assert match_segment(segment) == []


class TestGitRestore:
    @pytest.mark.parametrize(
        "segment",
        [
            "git restore a.txt",
            "git restore .",
            "git restore --worktree a.txt",
            "git restore --staged --worktree a.txt",
            "git restore -S -W a.txt",
            "git restore --source=HEAD~1 a.txt",
        ],
    )
    def test_work_tree_restore_matches(self, segment):
        assert only(segment).pattern_id is PatternId.GIT_RESTORE

    @pytest.mark.parametrize(
        "segment",
        ["git restore --staged a.txt", "git restore -S a.txt", "git restore"],
    )
    def test_index_only_or_empty_restore_matches_nothing(self, segment):
        assert match_segment(segment) == []

    def test_path_operands_become_raw_targets(self):
        assert only("git restore a.txt dir/b.txt").raw_targets == ("a.txt", "dir/b.txt")


class TestGitStashUntracked:
    @pytest.mark.parametrize(
        "segment",
        [
            "git stash -u",
            "git stash --include-untracked",
            "git stash push -u",
            "git stash push --include-untracked -m wip",
            "git stash save -u wip",
        ],
    )
    def test_include_untracked_matches(self, segment):
        assert only(segment).pattern_id is PatternId.GIT_STASH_UNTRACKED

    @pytest.mark.parametrize(
        "segment",
        ["git stash", "git stash push", "git stash pop", "git stash list", "git stash drop"],
    )
    def test_plain_stash_matches_nothing(self, segment):
        assert match_segment(segment) == []

    def test_pathspec_after_double_dash(self):
        assert only("git stash push -u -- a.txt").raw_targets == ("a.txt",)

    def test_save_operands_are_a_message_not_paths(self):
        assert only("git stash save -u wip").raw_targets == ()


class TestRm:
    @pytest.mark.parametrize(
        "segment",
        [
            "rm a.txt",
            "rm -f a.txt",
            "rm -r build",
            "rm -R build",
            "rm -rf build/",
            "rm -fr build/",
            "rm --recursive --force build",
            "rm a b c",
            "/bin/rm a.txt",
            "sudo rm -rf build",
            "sudo -u root rm a.txt",
            "FOO=1 rm a.txt",
        ],
    )
    def test_rm_matches(self, segment):
        assert only(segment).pattern_id is PatternId.RM

    @pytest.mark.parametrize("segment", ["rmdir build", "echo rm a", "ls", "git rm a.txt"])
    def test_not_rm(self, segment):
        assert PatternId.RM not in [m.pattern_id for m in match_segment(segment)]

    def test_flags_are_normalized(self):
        assert only("rm -rf x").flags == frozenset({"--recursive", "--force"})
        assert only("rm -R x").flags == frozenset({"--recursive"})
        assert only("rm --force x").flags == frozenset({"--force"})

    def test_operands_and_double_dash(self):
        assert only("rm -rf a b/c").raw_targets == ("a", "b/c")
        assert only("rm -- -weird").raw_targets == ("-weird",)

    def test_quotes_are_removed_from_operands(self):
        assert only('rm -f "my file.txt"').raw_targets == ("my file.txt",)
        assert only("rm -f 'a b' c").raw_targets == ("a b", "c")


class TestMvOverwrite:
    @pytest.mark.parametrize(
        "segment",
        ["mv a b", "mv -f a b", "mv a b c/", "mv -t dir a b", "mv --target-directory=dir a"],
    )
    def test_mv_matches(self, segment):
        assert only(segment).pattern_id is PatternId.MV_OVERWRITE

    @pytest.mark.parametrize("segment", ["mv a", "mv", "mv -t dir"])
    def test_mv_without_destination_matches_nothing(self, segment):
        assert match_segment(segment) == []

    def test_destination_is_the_last_operand(self):
        match = only("mv a b dest")
        assert match.raw_targets == ("dest",)
        assert match.sources == ("a", "b")

    def test_target_directory_option_names_the_destination(self):
        match = only("mv -t dest a b")
        assert match.raw_targets == ("dest",)
        assert match.sources == ("a", "b")


class TestTruncateRedirect:
    """Requirement 4.9 and 4.11. Existence is checked later by hook.py."""

    @pytest.mark.parametrize(
        ("segment", "target"),
        [
            ("echo hi > out.txt", "out.txt"),
            ("echo hi >out.txt", "out.txt"),
            ("echo hi 1> out.txt", "out.txt"),
            ("cmd 2> err.log", "err.log"),
            ("cmd >| out.txt", "out.txt"),
            ("cmd &> out.txt", "out.txt"),
            (": > out.txt", "out.txt"),
            ("echo hi > 'my file.txt'", "my file.txt"),
        ],
    )
    def test_truncating_redirect_matches(self, segment, target):
        match = only(segment)
        assert match.pattern_id is PatternId.TRUNCATE_REDIRECT
        assert match.raw_targets == (target,)

    @pytest.mark.parametrize(
        "segment",
        [
            "echo hi >> out.txt",
            "echo hi 2>> err.log",
            "cmd &>> out.txt",
            "cat < in.txt",
            "cmd > /dev/null",
            "cmd 2> /dev/null",
            "cmd 2>&1",
            "cmd >&2",
            "cmd >&-",
            "echo '>' out.txt",
            'echo ">"',
        ],
    )
    def test_non_truncating_forms_match_nothing(self, segment):
        assert match_segment(segment) == []

    def test_append_alone_creates_no_pattern(self):
        assert ids("echo hi >> out.txt") == ()

    def test_append_does_not_hide_another_pattern(self):
        assert ids("rm a.txt >> log.txt") == (PatternId.RM,)

    def test_truncate_and_command_pattern_in_one_segment(self):
        found = [m.pattern_id for m in match_segment("rm x > log")]
        assert found == [PatternId.RM, PatternId.TRUNCATE_REDIRECT]


class TestFindDelete:
    @pytest.mark.parametrize(
        "segment",
        [
            "find . -name '*.tmp' -delete",
            "find build -type f -delete",
            "find -delete",
            "find . ( -name a -o -name b ) -delete",
            "find . -mindepth 1 -delete",
        ],
    )
    def test_delete_action_matches(self, segment):
        match = only(segment)
        assert match.pattern_id is PatternId.FIND_DELETE
        assert match.flags == frozenset({"-delete"})

    @pytest.mark.parametrize(
        "segment",
        [
            "find . -name '*.tmp'",
            "find . -type f -print",
            "find . -name -delete",  # -delete is the argument of -name here
            "find . -exec echo {} +",
        ],
    )
    def test_without_delete_action_matches_nothing(self, segment):
        assert match_segment(segment) == []

    def test_start_paths_are_raw_targets(self):
        assert only("find a b -name x -delete").raw_targets == ("a", "b")
        assert only("find -name x -delete").raw_targets == ()


class TestSegmentSplitting:
    """Requirement 5.1."""

    def test_every_separator_splits(self):
        text = "a1; b2 && c3 || d4 | e5 & f6\ng7"
        assert split_segments(text) == ["a1", "b2", "c3", "d4", "e5", "f6", "g7"]

    def test_separators_inside_quotes_do_not_split(self):
        assert split_segments('echo "a; b && c"') == ['echo "a; b && c"']
        assert split_segments("echo 'a | b'") == ["echo 'a | b'"]

    def test_redirection_operators_do_not_split(self):
        assert split_segments("cmd 2>&1") == ["cmd 2>&1"]
        assert split_segments("cmd &> out.log") == ["cmd &> out.log"]
        assert split_segments("cmd >| out.log") == ["cmd >| out.log"]

    def test_empty_segments_are_dropped(self):
        assert split_segments(";; a ;; b ;;") == ["a", "b"]
        assert split_segments("") == []
        assert split_segments("   \n  ") == []

    def test_comment_is_dropped(self):
        assert split_segments("ls # rm -rf /") == ["ls"]
        assert ids("ls # rm -rf /") == ()

    def test_line_continuation_joins_lines(self):
        assert ids("rm \\\n -rf build") == (PatternId.RM,)

    def test_quoted_hash_is_not_a_comment(self):
        assert ids("echo hi; rm 'a#b'") == (PatternId.RM,)

    def test_non_string_input_is_a_parse_failure_not_an_error(self):
        result = split_command(None)  # type: ignore[arg-type]
        assert result.segments == ()
        assert result.parse_failure is True


class TestShellWrappers:
    """Requirement 5.2."""

    @pytest.mark.parametrize("shell", ["sh", "bash", "zsh", "/bin/bash", "/usr/bin/zsh"])
    def test_dash_c_script_is_evaluated(self, shell):
        assert ids(f'{shell} -c "rm -rf build"') == (PatternId.RM,)

    def test_wrapped_command_yields_the_inner_segments(self):
        assert split_segments('bash -c "rm -rf build"') == ["rm -rf build"]

    def test_single_quoted_script(self):
        assert ids("sh -c 'git clean -fd'") == (PatternId.GIT_CLEAN,)

    def test_compound_script_is_split(self):
        assert split_segments('bash -c "echo hi; rm x && ls"') == ["echo hi", "rm x", "ls"]

    def test_option_cluster_containing_c(self):
        assert ids("bash -lc 'rm x'") == (PatternId.RM,)

    def test_leading_assignment_and_path_prefix(self):
        assert ids("FOO=1 /bin/bash -c 'rm x'") == (PatternId.RM,)

    def test_nested_wrappers(self):
        assert ids("""bash -c "sh -c 'rm x'" """) == (PatternId.RM,)

    def test_wrapper_matches_same_as_direct(self):
        direct = ids("git reset --hard")
        assert ids('bash -c "git reset --hard"') == direct
        assert ids("zsh -c 'git reset --hard'") == direct

    def test_shell_running_a_script_file_is_not_descended(self):
        assert split_segments("bash script.sh") == ["bash script.sh"]
        assert ids("bash script.sh") == ()

    def test_wrapper_with_no_script_matches_nothing(self):
        assert ids("bash -c") == ()

    def test_wrapped_and_outer_segments_both_match(self):
        assert ids("bash -c 'rm a'; git clean -fd") == (PatternId.RM, PatternId.GIT_CLEAN)


class TestPrefixAndGrouping:
    @pytest.mark.parametrize(
        "segment",
        ["(rm x)", "true && (rm -rf x)", "{ rm x", "then rm x", "env FOO=1 rm x", "nohup rm x"],
    )
    def test_command_behind_prefix_or_grouping_matches(self, segment):
        assert PatternId.RM in ids(segment)

    def test_command_lookup_is_not_an_execution(self):
        assert ids("command -v rm") == ()


class TestGitDashC:
    """Requirement 5.3."""

    def test_dash_c_dir_is_recorded_and_pattern_still_matches(self):
        match = only("git -C sub clean -fd")
        assert match.pattern_id is PatternId.GIT_CLEAN
        assert match.git_dirs == ("sub",)

    def test_repeated_dash_c_keeps_order(self):
        assert only("git -C a -C b reset --hard").git_dirs == ("a", "b")

    def test_no_dash_c_means_no_git_dirs(self):
        assert only("git clean -fd").git_dirs == ()

    @pytest.mark.parametrize(
        ("segment", "pattern"),
        [
            ("git -C sub clean -fd", PatternId.GIT_CLEAN),
            ("git -C sub reset --hard", PatternId.GIT_RESET_HARD),
            ("git -C sub checkout .", PatternId.GIT_CHECKOUT),
            ("git -C sub restore a.txt", PatternId.GIT_RESTORE),
            ("git -C sub stash -u", PatternId.GIT_STASH_UNTRACKED),
        ],
    )
    def test_every_git_pattern_accepts_dash_c(self, segment, pattern):
        assert only(segment).pattern_id is pattern

    def test_targets_resolve_against_dash_c_dir(self):
        match = only("git -C sub clean -fd out")
        assert resolve_match_targets(match, "/ws") == (ResolvedTarget("out", "/ws/sub/out", False),)

    def test_chained_dash_c_resolves_each_against_the_previous(self):
        match = only("git -C a -C b clean -f x")
        assert resolve_match_targets(match, "/ws")[0].path == "/ws/a/b/x"

    def test_absolute_dash_c_dir_replaces_base(self):
        match = only("git -C /elsewhere clean -f x")
        assert resolve_match_targets(match, "/ws")[0].path == "/elsewhere/x"

    def test_unresolvable_dash_c_dir_makes_relative_targets_unresolvable(self):
        match = only("git -C $DIR clean -f x")
        assert resolve_match_targets(match, "/ws")[0].path is None

    def test_without_dash_c_targets_resolve_against_base(self):
        match = only("git clean -f x")
        assert resolve_match_targets(match, "/ws")[0].path == "/ws/x"


class TestCompoundCommands:
    """Requirement 5.5."""

    def test_every_pattern_in_a_compound_command_is_reported(self):
        command = "git clean -fd && rm -rf build; find . -name x -delete"
        assert ids(command) == (PatternId.GIT_CLEAN, PatternId.RM, PatternId.FIND_DELETE)

    def test_all_nine_patterns_in_one_command(self):
        command = (
            "git clean -fd; git reset --hard; git checkout .; git restore a; "
            "git stash -u; rm x; mv a b; echo hi > f; find . -delete"
        )
        assert set(ids(command)) == set(PatternId)
        assert len(ids(command)) == 9

    def test_pattern_ids_are_deduplicated_but_matches_are_kept(self):
        result = match_command("rm a; rm b && rm c")
        assert result.pattern_ids == (PatternId.RM,)
        assert len(result.matches) == 3

    def test_first_seen_order(self):
        assert ids("rm a; git clean -f; rm b") == (PatternId.RM, PatternId.GIT_CLEAN)

    def test_non_matching_segments_are_ignored(self):
        assert ids("ls && echo hi | cat; git status") == ()

    def test_pipeline_member_matches(self):
        assert ids("echo x | xargs rm") == (PatternId.RM,)

    def test_wrapper_inside_compound(self):
        assert ids("ls && bash -c 'mv a b' || rm x") == (PatternId.MV_OVERWRITE, PatternId.RM)

    def test_empty_and_harmless_commands_match_nothing(self):
        for command in ("", "   ", "ls -la", "git status", "git log --oneline", "echo hello"):
            result = match_command(command)
            assert result.matches == ()
            assert result.pattern_ids == ()
            assert result.parse_failure is False


class TestParseFailure:
    """Requirement 5.7."""

    @pytest.mark.parametrize(
        "command",
        [
            'rm -rf "build',
            "git clean -fd 'x",
            "mv a 'b",
            "find . -name 'x -delete",
            "rm x \\",
            'bash -c "rm -rf build',
        ],
    )
    def test_untokenizable_text_with_pattern_word_is_a_parse_failure(self, command):
        result = match_command(command)
        assert result.tokenize_failed is True
        assert result.parse_failure is True

    @pytest.mark.parametrize("command", ['echo "unbalanced', "ls foo \\", "cat 'x"])
    def test_untokenizable_text_without_pattern_word_is_not_a_parse_failure(self, command):
        result = match_command(command)
        assert result.tokenize_failed is True
        assert result.parse_failure is False

    @pytest.mark.parametrize(
        "command",
        ["rm -rf build", 'rm "a b"', "git clean -fd", "echo 'ok'", "ls"],
    )
    def test_clean_text_is_not_a_failure(self, command):
        result = match_command(command)
        assert result.tokenize_failed is False
        assert result.parse_failure is False

    def test_split_command_reports_the_flag(self):
        assert split_command('rm "x').parse_failure is True
        assert split_command("rm x").parse_failure is False

    def test_tokenize_reports_the_flag_and_keeps_later_words(self):
        result = tokenize("rm 'x y")
        assert result.parse_failure is True
        assert result.tokens[0].text == "rm"
        assert len(result.tokens) >= 2

    def test_trailing_backslash_is_a_failure(self):
        assert tokenize("rm x \\").parse_failure is True

    def test_keyword_scan_survives_unparsable_text(self):
        assert mentions_pattern_keyword('echo "unbalanced rm') is True
        assert mentions_pattern_keyword("/usr/bin/git status") is True
        assert mentions_pattern_keyword('echo "unbalanced') is False
        assert mentions_pattern_keyword("echo hi") is False
        assert mentions_pattern_keyword(None) is False  # type: ignore[arg-type]

    def test_non_string_command_does_not_raise(self):
        result = match_command(None)  # type: ignore[arg-type]
        assert result.matches == ()
        assert result.tokenize_failed is True


class TestTokenPredicates:
    """Requirement 1.11, 5.8 and 7.9: one shared rule for directory and target tokens."""

    @pytest.mark.parametrize(
        "token",
        [
            "$HOME",
            "$HOME/build",
            "${BUILD_DIR}",
            "$(pwd)",
            "`pwd`",
            "$1",
            "*.tmp",
            "build/*",
            "file?.txt",
            "[ab]c",
            "{a,b}",
            "{1..3}",
            "",
            None,
        ],
    )
    def test_unresolvable(self, token):
        assert is_unresolvable_token(token) is True

    @pytest.mark.parametrize("token", ["build", "src/dir", "../up", "/abs/path", "~", "~/x", "a b", "-", "cost$"])
    def test_resolvable(self, token):
        assert is_unresolvable_token(token) is False

    def test_dash_is_only_special_for_cd(self):
        # "-" is an ordinary file name for rm and mv, so the shared predicate
        # accepts it. resolve_cd_chain and resolve_dirs reject it for cd.
        assert is_unresolvable_token("-") is False
        assert resolve_cd_chain("cd - && rm x").leading[0].resolvable is False

    def test_glob_is_not_a_dynamic_expansion(self):
        assert is_glob("*.tmp") is True
        assert has_dynamic_expansion("*.tmp") is False
        assert is_glob("{a,b}") is False
        assert has_dynamic_expansion("{a,b}") is True
        assert is_glob("a[b") is False

    def test_dynamic_expansion(self):
        assert has_dynamic_expansion("$(x)") is True
        assert has_dynamic_expansion("plain") is False


class TestCdChain:
    """Requirement 1.8, 1.11, 5.4 and 5.8."""

    def test_leading_cd_segments_joined_by_and(self):
        result = resolve_cd_chain("cd a && cd b && rm x")
        assert [t.token for t in result.leading] == ["a", "b"]
        assert all(t.resolvable for t in result.leading)
        assert result.non_leading == ()
        assert result.parse_failure is False

    def test_leading_cd_token_records_its_segment_index(self):
        result = resolve_cd_chain("cd a && cd b && rm x")
        assert result.leading == (CdToken(0, "a", True), CdToken(1, "b", True))

    def test_command_without_cd(self):
        result = resolve_cd_chain("rm -rf build")
        assert result.leading == ()
        assert result.non_leading == ()
        assert len(result.segments) == 1
        assert result.segments[0].cds == ()
        assert result.segments[0].unresolvable is False

    def test_cd_joined_by_semicolon_is_not_leading(self):
        result = resolve_cd_chain("cd a; rm x")
        assert result.leading == ()
        assert [t.token for t in result.non_leading] == ["a"]

    def test_cd_after_another_command_is_not_leading(self):
        result = resolve_cd_chain("echo hi && cd sub && rm x")
        assert result.leading == ()
        assert result.non_leading == (CdToken(1, "sub", True),)

    def test_lone_cd_is_not_leading(self):
        result = resolve_cd_chain("cd a")
        assert result.leading == ()

    def test_leading_then_non_leading(self):
        result = resolve_cd_chain("cd a && echo hi && cd b && rm x")
        assert [t.token for t in result.leading] == ["a"]
        assert [t.token for t in result.non_leading] == ["b"]

    @pytest.mark.parametrize(
        ("command", "token"),
        [
            ("cd $DIR && rm x", "$DIR"),
            ("cd $(pwd) && rm x", "$(pwd)"),
            ("cd `pwd` && rm x", "`pwd`"),
            ("cd *.d && rm x", "*.d"),
            ("cd - && rm x", "-"),
            ("cd && rm x", ""),
        ],
    )
    def test_unresolvable_leading_cd(self, command, token):
        result = resolve_cd_chain(command)
        assert len(result.leading) == 1
        assert result.leading[0].token == token
        assert result.leading[0].resolvable is False

    def test_cd_options_and_double_dash_are_skipped(self):
        assert resolve_cd_chain("cd -P sub && rm x").leading[0].token == "sub"
        assert resolve_cd_chain("cd -- sub && rm x").leading[0].token == "sub"

    def test_non_leading_cd_applies_to_later_segments_only(self):
        result = resolve_cd_chain("echo hi && cd sub && rm x")
        assert result.segments[0].cds == ()
        assert result.segments[1].cds == ()
        assert result.segments[2].cds == (CdToken(1, "sub", True),)
        assert resolve_segment_base("/ws", result.segments[2]) == "/ws/sub"

    def test_relative_targets_resolve_against_non_leading_cd(self):
        result = resolve_cd_chain("echo hi && cd sub && rm x")
        base = resolve_segment_base("/ws", result.segments[2])
        match = only("rm x")
        assert resolve_match_targets(match, base) == (ResolvedTarget("x", "/ws/sub/x", False),)

    def test_chained_non_leading_cds_accumulate(self):
        result = resolve_cd_chain("echo; cd a; cd b; rm x")
        assert resolve_segment_base("/ws", result.segments[3]) == "/ws/a/b"

    def test_unresolvable_non_leading_cd_marks_later_segments(self):
        result = resolve_cd_chain("echo hi; cd $X; rm f")
        later = result.segments[2]
        assert later.unresolvable is True
        assert resolve_segment_base("/ws", later) is None
        match = only("rm f")
        assert resolve_match_targets(match, None)[0].path is None

    @pytest.mark.parametrize("command", ["echo; cd; rm f", "echo; cd -; rm f"])
    def test_cd_without_operand_or_with_dash_is_unresolvable(self, command):
        result = resolve_cd_chain(command)
        assert result.segments[2].unresolvable is True

    def test_cd_inside_a_wrapper_does_not_leak_out(self):
        result = resolve_cd_chain('bash -c "cd sub && rm x"; rm y')
        inside, after = result.segments[1], result.segments[2]
        assert [t.token for t in inside.cds] == ["sub"]
        assert after.cds == ()

    def test_segments_align_with_split_command(self):
        command = "cd a && echo hi; bash -c 'cd b; rm x' | cat"
        assert len(resolve_cd_chain(command).segments) == len(split_command(command).segments)

    def test_parse_failure_is_reported(self):
        assert resolve_cd_chain('cd "a && rm x').parse_failure is True

    def test_non_string_input_does_not_raise(self):
        result = resolve_cd_chain(None)  # type: ignore[arg-type]
        assert result.leading == ()
        assert result.parse_failure is True


class TestPathHelpers:
    def test_join_dir(self):
        assert join_dir("/ws", "x") == "/ws/x"
        assert join_dir("/ws/", "x") == "/ws/x"
        assert join_dir("/ws", "../x") == "/ws/../x"  # no lexical collapsing
        assert join_dir("/ws", "/abs") == "/abs"
        assert join_dir("/ws", "~/x") == "~/x"
        assert join_dir("/ws", "") == "/ws"
        assert join_dir("", "x") == "x"

    def test_resolve_dirs(self):
        assert resolve_dirs("/ws", []) == "/ws"
        assert resolve_dirs("/ws", ["a", "b"]) == "/ws/a/b"
        assert resolve_dirs("/ws", ["/abs", "b"]) == "/abs/b"
        assert resolve_dirs(None, ["a"]) is None
        assert resolve_dirs(None, ["/abs"]) == "/abs"
        assert resolve_dirs("/ws", ["-"]) is None
        assert resolve_dirs("/ws", ["$X"]) is None

    def test_resolve_targets_plain_glob_and_dynamic(self):
        result = resolve_targets("/ws", ["a.txt", "*.tmp", "$X", "/abs/f", "~/f"])
        assert result == (
            ResolvedTarget("a.txt", "/ws/a.txt", False),
            ResolvedTarget("*.tmp", "/ws/*.tmp", True),
            ResolvedTarget("$X", None, False),
            ResolvedTarget("/abs/f", "/abs/f", False),
            ResolvedTarget("~/f", "~/f", False),
        )

    def test_resolve_targets_with_unknown_base(self):
        result = resolve_targets(None, ["rel", "/abs"])
        assert result[0].path is None
        assert result[1].path == "/abs"


class TestEveryPatternHasAPositiveExample:
    """A guard so that a new Pattern_Id cannot be added without a detect example."""

    EXAMPLES = {
        PatternId.GIT_CLEAN: "git clean -fd",
        PatternId.GIT_RESET_HARD: "git reset --hard",
        PatternId.GIT_CHECKOUT: "git checkout -- a.txt",
        PatternId.GIT_RESTORE: "git restore a.txt",
        PatternId.GIT_STASH_UNTRACKED: "git stash -u",
        PatternId.RM: "rm -rf build",
        PatternId.MV_OVERWRITE: "mv a b",
        PatternId.TRUNCATE_REDIRECT: "echo hi > out.txt",
        PatternId.FIND_DELETE: "find . -name '*.tmp' -delete",
    }

    def test_examples_cover_the_closed_set(self):
        assert set(self.EXAMPLES) == set(PatternId)

    @pytest.mark.parametrize("pattern", list(PatternId))
    def test_example_matches_exactly_its_pattern(self, pattern):
        assert ids(self.EXAMPLES[pattern]) == (pattern,)

    @pytest.mark.parametrize("pattern", list(PatternId))
    def test_example_matches_inside_a_bash_wrapper(self, pattern):
        wrapped = f"bash -c {self.EXAMPLES[pattern]!r}"
        assert ids(wrapped) == (pattern,)


# ===========================================================================
# Section B: property tests (tasks 2.5 to 2.12 append below this line)
# ===========================================================================

# ---------------------------------------------------------------------------
# Property 1: Detect never raises (task 2.5)
#
# Every public entry point of detect.py must return a well-typed result for
# any input, however malformed, oversized or oddly quoted. Inputs are
# synthetic text only. No filesystem, no temp directory.
# ---------------------------------------------------------------------------

from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from reliquary.detect import (  # noqa: E402
    CdResolution,
    CommandMatch,
    PatternMatch,
    SegmentCd,
    SplitResult,
    Token,
    TokenizeResult,
)

P1_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[
        HealthCheck.too_slow,
        HealthCheck.data_too_large,
        HealthCheck.large_base_example,
        HealthCheck.filter_too_much,
    ],
)
P1_HEAVY_SETTINGS = settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=list(HealthCheck),
)

# Fragments that stress the tokenizer, the splitter and the matchers.
P1_FRAGMENTS = [
    "git", "clean", "-f", "-fd", "-fdx", "-n", "--force", "--dry-run", "reset",
    "--hard", "checkout", "--", ".", "restore", "--staged", "stash", "-u", "push",
    "save", "-C", " ", "  ", "\t", "\n", "\r\n", "\\\n", ";", "&&", "||", "|",
    "&", "|&", ">", ">>", ">|", "&>", "2>&1", "<", "<<", "<<<", "'", '"', "\\",
    "`", "$(", ")", "(", "{", "}", "$", "${", "$((", "#", "bash -c", "sh -c",
    "zsh -c", "-lc", "bash -c '", 'bash -c "', "cd", "cd -", "cd --", "rm",
    "-rf", "-r", "mv", "find", "-delete", "-exec", "{}", "sudo", "env", "FOO=bar",
    "xargs", "command -v", "*", "?", "[", "]", "~", "\x00", "\x1b[0m", "\u00e9",
    "\u202e", "\u200b", "\ud800", "\udfff", "\U0001f480",
]  # fmt: skip

P1_LEAVES = [
    "rm -rf build",
    "git clean -fdx",
    "git reset --hard",
    "cd /x && rm y",
    "find . -name '*.tmp' -delete",
    "echo hi > f",
    "mv a b",
    "git -C sub checkout -- a b",
    "git stash -u",
    "",
]

_p1_any_char = st.one_of(
    st.characters(min_codepoint=0, max_codepoint=0x10FFFF),
    st.sampled_from(["\ud800", "\udbff", "\udc00", "\udfff", "\x00", "\x7f", "\x85"]),
)

P1_ARBITRARY_TEXT = st.text(alphabet=_p1_any_char, max_size=300)

P1_CONTROL_TEXT = st.text(
    alphabet=st.characters(min_codepoint=0, max_codepoint=0x9F), max_size=200
)

# Raw bytes decoded so that invalid UTF-8 becomes lone surrogates.
P1_BYTES_TEXT = st.binary(max_size=300).map(
    lambda b: b.decode("utf-8", errors="surrogateescape")
)

P1_SHELLISH_TEXT = st.one_of(
    st.lists(st.sampled_from(P1_FRAGMENTS), max_size=40).map("".join),
    st.lists(st.sampled_from(P1_FRAGMENTS), max_size=40).map(" ".join),
)

P1_HUGE_TEXT = st.builds(
    lambda frag, count, tail: frag * count + tail,
    st.sampled_from(P1_FRAGMENTS),
    st.integers(min_value=1000, max_value=20000),
    st.text(alphabet=_p1_any_char, max_size=20),
)


def _p1_wrap(inner: str, style: int) -> str:
    """Wrap inner in one more level of shell nesting."""
    if style == 0:
        return "bash -c '" + inner.replace("'", "'\\''") + "'"
    if style == 1:
        return 'sh -c "' + inner.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if style == 2:
        return "zsh -lc '" + inner.replace("'", "'\\''") + "'"
    if style == 3:
        return "(" + inner + ")"
    if style == 4:
        return "$(" + inner + ")"
    if style == 5:
        return "bash -c " + inner
    if style == 6:
        return "sudo env X=1 bash -c '" + inner.replace("'", "'\\''") + "'"
    return "bash -c '" + inner  # unbalanced on purpose


def _p1_nest(leaf: str, styles: list[int]) -> str:
    text = leaf
    for style in styles:
        if len(text) > 100_000:
            break
        text = _p1_wrap(text, style)
    return text


P1_NESTED_TEXT = st.builds(
    _p1_nest,
    st.one_of(st.sampled_from(P1_LEAVES), P1_SHELLISH_TEXT),
    st.lists(st.integers(min_value=0, max_value=7), max_size=40),
)

P1_NON_STRINGS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(),
    st.binary(max_size=50),
    st.lists(st.text(max_size=10), max_size=5),
    st.tuples(st.text(max_size=5)),
    st.dictionaries(st.text(max_size=5), st.integers(), max_size=3),
    st.just(object()),
    st.just(...),
)

P1_ANY_TEXT = st.one_of(
    P1_ARBITRARY_TEXT, P1_CONTROL_TEXT, P1_BYTES_TEXT, P1_SHELLISH_TEXT, P1_NESTED_TEXT
)


def _p1_is_str_tuple(value: object) -> bool:
    return isinstance(value, tuple) and all(isinstance(v, str) for v in value)


def _p1_check_pattern_match(match: object) -> None:
    assert isinstance(match, PatternMatch)
    assert isinstance(match.pattern_id, PatternId)
    assert _p1_is_str_tuple(match.raw_targets)
    assert isinstance(match.flags, frozenset)
    assert all(isinstance(f, str) for f in match.flags)
    assert _p1_is_str_tuple(match.git_dirs)
    assert _p1_is_str_tuple(match.argv)
    assert _p1_is_str_tuple(match.sources)


def _p1_check_tokenize(result: object) -> None:
    assert isinstance(result, TokenizeResult)
    assert isinstance(result.parse_failure, bool)
    assert isinstance(result.tokens, tuple)
    for token in result.tokens:
        assert isinstance(token, Token)
        assert isinstance(token.text, str)
        assert isinstance(token.quoted, bool)


def _p1_check_split(result: object) -> None:
    assert isinstance(result, SplitResult)
    assert isinstance(result.parse_failure, bool)
    assert _p1_is_str_tuple(result.segments)
    assert all(segment != "" for segment in result.segments)


def _p1_check_command_match(result: object) -> None:
    assert isinstance(result, CommandMatch)
    assert isinstance(result.tokenize_failed, bool)
    assert isinstance(result.parse_failure, bool)
    assert isinstance(result.matches, tuple)
    for match in result.matches:
        _p1_check_pattern_match(match)
    assert isinstance(result.pattern_ids, tuple)
    assert all(isinstance(p, PatternId) for p in result.pattern_ids)
    # pattern_ids lists each matched id once, in first-seen order.
    first_seen: list[PatternId] = []
    for match in result.matches:
        if match.pattern_id not in first_seen:
            first_seen.append(match.pattern_id)
    assert result.pattern_ids == tuple(first_seen)
    # parse_failure is the narrower flag of Requirement 5.7.
    if result.parse_failure:
        assert result.tokenize_failed


def _p1_check_cd_resolution(result: object, segment_count: int | None) -> None:
    assert isinstance(result, CdResolution)
    assert isinstance(result.parse_failure, bool)
    for group in (result.leading, result.non_leading):
        assert isinstance(group, tuple)
        for cd in group:
            assert isinstance(cd, CdToken)
            assert isinstance(cd.segment_index, int)
            assert isinstance(cd.token, str)
            assert isinstance(cd.resolvable, bool)
    assert isinstance(result.segments, tuple)
    for pos, seg in enumerate(result.segments):
        assert isinstance(seg, SegmentCd)
        assert seg.segment_index == pos
        assert isinstance(seg.unresolvable, bool)
        assert isinstance(seg.cds, tuple)
        assert all(isinstance(c, CdToken) for c in seg.cds)
    if segment_count is not None:
        assert len(result.segments) == segment_count


def _p1_exercise_text(text: str) -> None:
    """Call every public text entry point on text and check each result."""
    tokenized = tokenize(text)
    _p1_check_tokenize(tokenized)

    split = split_command(text)
    _p1_check_split(split)
    segments = split_segments(text)
    assert isinstance(segments, list)
    assert tuple(segments) == split.segments

    for segment in split.segments:
        found = match_segment(segment)
        assert isinstance(found, list)
        for match in found:
            _p1_check_pattern_match(match)

    command_match = match_command(text)
    _p1_check_command_match(command_match)
    assert command_match == match_command(text)  # deterministic
    assert command_match.tokenize_failed == split.parse_failure

    assert isinstance(mentions_pattern_keyword(text), bool)
    assert isinstance(is_glob(text), bool)
    assert isinstance(has_dynamic_expansion(text), bool)
    assert isinstance(is_unresolvable_token(text), bool)

    cd = resolve_cd_chain(text)
    _p1_check_cd_resolution(cd, len(split.segments))
    assert cd.parse_failure == split.parse_failure

    # The pure path helpers take whatever the matchers extracted.
    for base in (None, "/w", text[:40]):
        for seg_cd in cd.segments:
            resolved = resolve_segment_base(base, seg_cd)
            assert resolved is None or isinstance(resolved, str)
        for match in command_match.matches:
            targets = resolve_match_targets(match, base)
            assert isinstance(targets, tuple)
            for target in targets:
                assert isinstance(target, ResolvedTarget)
                assert isinstance(target.raw, str)
                assert target.path is None or isinstance(target.path, str)
                assert isinstance(target.glob, bool)
        resolved_dirs = resolve_dirs(base, [text, ".."])
        assert resolved_dirs is None or isinstance(resolved_dirs, str)
        for target in resolve_targets(base, [text]):
            assert isinstance(target, ResolvedTarget)
    assert isinstance(join_dir("/w", text), str)
    assert isinstance(join_dir(text, "x"), str)


# Feature: reliquary-core, Property 1: Detect never raises
@P1_SETTINGS
@given(P1_ARBITRARY_TEXT)
def test_detect_never_raises_on_arbitrary_unicode(text):
    _p1_exercise_text(text)


# Feature: reliquary-core, Property 1: Detect never raises
@P1_SETTINGS
@given(st.one_of(P1_CONTROL_TEXT, P1_BYTES_TEXT))
def test_detect_never_raises_on_control_characters_and_invalid_utf8(text):
    _p1_exercise_text(text)


# Feature: reliquary-core, Property 1: Detect never raises
@P1_SETTINGS
@given(P1_SHELLISH_TEXT)
def test_detect_never_raises_on_shell_syntax_soup(text):
    _p1_exercise_text(text)


# Feature: reliquary-core, Property 1: Detect never raises
@P1_HEAVY_SETTINGS
@given(P1_NESTED_TEXT)
def test_detect_never_raises_on_deeply_nested_wrappers(text):
    _p1_exercise_text(text)


# Feature: reliquary-core, Property 1: Detect never raises
@P1_HEAVY_SETTINGS
@given(P1_HUGE_TEXT)
def test_detect_never_raises_on_huge_input(text):
    _p1_exercise_text(text)


# Feature: reliquary-core, Property 1: Detect never raises
@P1_SETTINGS
@given(P1_NON_STRINGS)
def test_detect_never_raises_on_non_string_input(value):
    result = tokenize(value)
    _p1_check_tokenize(result)
    assert result.tokens == ()

    split = split_command(value)
    _p1_check_split(split)
    assert split.segments == ()

    assert split_segments(value) == []
    assert match_segment(value) == []

    command_match = match_command(value)
    _p1_check_command_match(command_match)
    assert command_match.pattern_ids == ()

    assert mentions_pattern_keyword(value) is False
    assert isinstance(is_glob(value), bool)
    assert isinstance(has_dynamic_expansion(value), bool)
    assert isinstance(is_unresolvable_token(value), bool)

    _p1_check_cd_resolution(resolve_cd_chain(value), 0)


# Feature: reliquary-core, Property 1: Detect never raises
@P1_SETTINGS
@given(st.sampled_from(P1_FRAGMENTS), st.integers(min_value=1, max_value=400))
def test_detect_never_raises_on_repeated_single_fragment(fragment, count):
    _p1_exercise_text(fragment * count)


# Feature: reliquary-core, Property 1: Detect never raises
@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        "\x00",
        "\ud800",
        "'",
        '"',
        "\\",
        "`",
        "$(",
        "bash -c",
        "bash -c '",
        "git",
        "git -C",
        "git clean -",
        "rm \\",
        "cd",
        "cd &&",
        "&& &&",
        ">",
        "2>&",
        "find -delete (",
        "x" * 1_000_000,
        "git clean -f " * 50_000,
        "bash -c '" * 5_000,
        "(" * 10_000,
        "$(" * 10_000,
        "; " * 100_000,
        "bash -c " * 1_000 + "rm -rf x",
    ],
)
def test_detect_never_raises_on_fixed_pathological_inputs(text):
    _p1_exercise_text(text)


# ---------------------------------------------------------------------------
# Property 2: Pattern families are matched precisely (task 2.6)
#
# Positive shapes of each of the nine families, with option permutations and
# combined short options, must match exactly that Pattern_Id and no other.
# Near-miss shapes (dry-run clean, append-only redirection, mv with no
# destination, index-only restore, and so on) must match nothing.
# Command text is synthetic. No filesystem, no temp directory.
# ---------------------------------------------------------------------------

from strategies import shell_safe_paths  # noqa: E402

P2_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)


def _p2_join(*parts: str) -> str:
    return " ".join(p for p in parts if p)


_p2_paths = st.lists(shell_safe_paths, min_size=1, max_size=3)
_p2_revs = st.sampled_from(["", "HEAD", "HEAD~1", "origin/main"])

# An optional git prefix: nothing, -C <dir> or -c <key=value>.
_p2_git_prefix = st.one_of(
    st.just("git"),
    shell_safe_paths.map(lambda d: f"git -C {d}"),
    st.just("git -c core.quotepath=off"),
)


@st.composite
def _p2_git_clean_force_tokens(draw):
    """Option tokens for git clean that include a force option, permuted."""
    extras = draw(st.sampled_from([(), ("d",), ("x",), ("X",), ("q",), ("d", "x"), ("d", "X")]))
    style = draw(st.sampled_from(["short_cluster", "separate", "long_force"]))
    letters = list(extras)
    if style == "short_cluster":
        cluster = draw(st.permutations(["f", *letters]))
        tokens = ["-" + "".join(cluster)]
    elif style == "separate":
        tokens = draw(st.permutations(["-f", *("-" + c for c in letters)]))
    else:
        tokens = draw(st.permutations(["--force", *("-" + c for c in letters)]))
    return list(tokens)


@st.composite
def p2_git_clean(draw):
    tokens = draw(_p2_git_clean_force_tokens())
    paths = draw(st.one_of(st.just([]), _p2_paths))
    tail = ["--", *paths] if paths and draw(st.booleans()) else paths
    return _p2_join(draw(_p2_git_prefix), "clean", *tokens, *tail), PatternId.GIT_CLEAN


@st.composite
def p2_git_reset_hard(draw):
    pieces = ["--hard", *draw(st.sampled_from([[], ["-q"]]))]
    pieces = list(draw(st.permutations(pieces)))
    rev = draw(_p2_revs)
    if rev and draw(st.booleans()):
        pieces.insert(0, rev)
    elif rev:
        pieces.append(rev)
    return _p2_join(draw(_p2_git_prefix), "reset", *pieces), PatternId.GIT_RESET_HARD


@st.composite
def p2_git_checkout(draw):
    prefix = draw(_p2_git_prefix)
    form = draw(st.sampled_from(["dot", "dash_dot", "dash_paths", "rev_dash_paths"]))
    if form == "dot":
        text = _p2_join(prefix, "checkout .")
    elif form == "dash_dot":
        text = _p2_join(prefix, "checkout -- .")
    elif form == "dash_paths":
        text = _p2_join(prefix, "checkout --", *draw(_p2_paths))
    else:
        rev = draw(st.sampled_from(["HEAD", "HEAD~1", "origin/main"]))
        text = _p2_join(prefix, "checkout", rev, "--", *draw(_p2_paths))
    return text, PatternId.GIT_CHECKOUT


@st.composite
def p2_git_restore(draw):
    opts = draw(
        st.sampled_from(
            [
                [],
                ["--worktree"],
                ["-W"],
                ["--staged", "--worktree"],
                ["-S", "-W"],
                ["--source=HEAD~1"],
                ["--worktree", "--source=HEAD"],
            ]
        )
    )
    opts = list(draw(st.permutations(opts)))
    operands = draw(st.one_of(st.just(["."]), _p2_paths))
    return _p2_join(draw(_p2_git_prefix), "restore", *opts, *operands), PatternId.GIT_RESTORE


@st.composite
def p2_git_stash_untracked(draw):
    verb = draw(st.sampled_from(["", "push", "save"]))
    flag = draw(st.sampled_from(["-u", "--include-untracked"]))
    extra = draw(st.sampled_from([[], ["-q"], ["-k"]]))
    flags = list(draw(st.permutations([flag, *extra])))
    # `save` takes a message, not paths. `push` and bare stash take pathspecs.
    tail = []
    if verb == "save":
        tail = draw(st.sampled_from([[], ["wip"]]))
    elif verb == "push" and draw(st.booleans()):
        tail = ["--", *draw(_p2_paths)]
    return _p2_join(draw(_p2_git_prefix), "stash", verb, *flags, *tail), PatternId.GIT_STASH_UNTRACKED


@st.composite
def p2_rm(draw):
    style = draw(st.sampled_from(["none", "cluster", "separate", "long"]))
    if style == "none":
        opts: list[str] = []
    elif style == "cluster":
        opts = ["-" + "".join(draw(st.permutations(draw(st.sampled_from([["r"], ["R"], ["f"], ["r", "f"], ["R", "f"]])))))]
    elif style == "separate":
        opts = list(draw(st.permutations(draw(st.sampled_from([["-r"], ["-f"], ["-r", "-f"], ["-R", "-f"]])))))
    else:
        opts = list(draw(st.permutations(draw(st.sampled_from([["--recursive"], ["--force"], ["--recursive", "--force"]])))))
    command = draw(st.sampled_from(["rm", "/bin/rm", "sudo rm"]))
    return _p2_join(command, *opts, *draw(_p2_paths)), PatternId.RM


@st.composite
def p2_mv_overwrite(draw):
    opts = draw(st.sampled_from([[], ["-f"], ["-v"], ["-f", "-v"], ["-fv"]]))
    if draw(st.booleans()):
        sources = draw(_p2_paths)
        dst = draw(shell_safe_paths)
        text = _p2_join("mv", *opts, *sources, dst)
    else:
        sources = draw(_p2_paths)
        dst = draw(shell_safe_paths)
        text = _p2_join("mv", *opts, "-t", dst, *sources)
    return text, PatternId.MV_OVERWRITE


@st.composite
def p2_truncate_redirect(draw):
    prefix = draw(st.sampled_from(["", ":", "echo hi", "printf x", "cat other_file"]))
    op = draw(st.sampled_from([">", ">|", "1>", "2>", "&>"]))
    target = draw(shell_safe_paths)
    if draw(st.booleans()):
        text = _p2_join(prefix, op, target)
    else:
        text = _p2_join(prefix, op + target)
    return text, PatternId.TRUNCATE_REDIRECT


@st.composite
def p2_find_delete(draw):
    starts = draw(st.one_of(st.just(["."]), st.lists(shell_safe_paths, min_size=1, max_size=2)))
    tests = draw(
        st.sampled_from(
            [
                [],
                ["-type", "f"],
                ["-name", "'*.tmp'"],
                ["-empty", "-type", "f"],
                ["-mindepth", "1"],
            ]
        )
    )
    return _p2_join("find", *starts, *tests, "-delete"), PatternId.FIND_DELETE


P2_POSITIVE_BY_FAMILY = {
    PatternId.GIT_CLEAN: p2_git_clean(),
    PatternId.GIT_RESET_HARD: p2_git_reset_hard(),
    PatternId.GIT_CHECKOUT: p2_git_checkout(),
    PatternId.GIT_RESTORE: p2_git_restore(),
    PatternId.GIT_STASH_UNTRACKED: p2_git_stash_untracked(),
    PatternId.RM: p2_rm(),
    PatternId.MV_OVERWRITE: p2_mv_overwrite(),
    PatternId.TRUNCATE_REDIRECT: p2_truncate_redirect(),
    PatternId.FIND_DELETE: p2_find_delete(),
}


def _p2_assert_exactly(segment: str, expected: PatternId) -> None:
    found = match_segment(segment)
    assert [m.pattern_id for m in found] == [expected], segment
    assert ids(segment) == (expected,), segment


@st.composite
def p2_git_clean_near_miss(draw):
    """git clean shapes that must match nothing: dry run, or no force."""
    kind = draw(st.sampled_from(["dry_cluster", "dry_separate", "dry_long", "no_force"]))
    prefix = draw(_p2_git_prefix)
    paths = draw(st.one_of(st.just([]), _p2_paths))
    if kind == "dry_cluster":
        letters = draw(st.permutations(["f", "n", *draw(st.sampled_from([[], ["d"], ["x"]]))]))
        opts = ["-" + "".join(letters)]
    elif kind == "dry_separate":
        opts = list(draw(st.permutations(["-f", "-n", *draw(st.sampled_from([[], ["-d"]]))])))
    elif kind == "dry_long":
        opts = list(draw(st.permutations(["--dry-run", draw(st.sampled_from(["-f", "--force", "-fd"]))])))
    else:
        opts = draw(st.sampled_from([[], ["-d"], ["-x"], ["-dx"], ["-q"]]))
    return _p2_join(prefix, "clean", *opts, *paths)


@st.composite
def p2_other_near_miss(draw):
    prefix = draw(_p2_git_prefix)
    path = draw(shell_safe_paths)
    rev = draw(st.sampled_from(["HEAD", "main", "v1.0"]))
    choices = [
        _p2_join(prefix, "reset --soft", rev),
        _p2_join(prefix, "reset --mixed"),
        _p2_join(prefix, "reset", "HEAD", path),
        _p2_join(prefix, "checkout", rev),
        _p2_join(prefix, "checkout -b", path),
        _p2_join(prefix, "restore --staged", path),
        _p2_join(prefix, "restore -S", path),
        _p2_join(prefix, "stash"),
        _p2_join(prefix, "stash push"),
        _p2_join(prefix, "stash pop"),
        _p2_join(prefix, "stash list"),
        _p2_join(prefix, "status"),
        _p2_join(prefix, "log --oneline"),
        _p2_join(prefix, "rm", path),
        _p2_join("rmdir", path),
        _p2_join("mv", path),
        "mv",
        _p2_join("mv -t", path),
        _p2_join("find", path, "-name '*.tmp'"),
        _p2_join("find", path, "-type f -print"),
        _p2_join("cat", path),
        _p2_join("ls -la", path),
        _p2_join("cat <", path),
        _p2_join("echo hi >>", path),
        _p2_join("echo hi 2>>", path),
        _p2_join("cmd &>>", path),
        "cmd 2>&1",
        "cmd > /dev/null",
        "echo hello",
        "pwd",
    ]
    return draw(st.sampled_from(choices))


P2_NEAR_MISSES = st.one_of(p2_git_clean_near_miss(), p2_other_near_miss())


# Feature: reliquary-core, Property 2: Pattern families are matched precisely
@P2_SETTINGS
@given(st.data(), st.sampled_from(list(PatternId)))
def test_each_family_shape_matches_exactly_its_pattern_id(data, family):
    segment, expected = data.draw(P2_POSITIVE_BY_FAMILY[family])
    assert expected is family
    _p2_assert_exactly(segment, expected)


# Feature: reliquary-core, Property 2: Pattern families are matched precisely
@P2_SETTINGS
@given(
    st.one_of(*P2_POSITIVE_BY_FAMILY.values()),
)
def test_any_family_shape_matches_exactly_its_pattern_id(case):
    segment, expected = case
    _p2_assert_exactly(segment, expected)


# Feature: reliquary-core, Property 2: Pattern families are matched precisely
@P2_SETTINGS
@given(P2_NEAR_MISSES)
def test_excluded_near_miss_shapes_match_no_pattern_id(segment):
    assert match_segment(segment) == [], segment
    assert match_command(segment).pattern_ids == (), segment


# Feature: reliquary-core, Property 2: Pattern families are matched precisely
@P2_SETTINGS
@given(
    st.lists(shell_safe_paths, min_size=1, max_size=3),
    shell_safe_paths,
    st.sampled_from(["", ">", ">>"]),
)
def test_matched_targets_follow_the_command_shape(sources, dst, redirect):
    # rm: every operand is a target, in order.
    assert only("rm -rf " + " ".join(sources)).raw_targets == tuple(sources)
    # mv: the destination is the last operand and the rest are sources.
    mv = only(_p2_join("mv", *sources, dst))
    assert mv.raw_targets == (dst,)
    assert mv.sources == tuple(sources)
    # Redirection: only the truncating form matches, and its target is the file.
    segment = _p2_join("echo hi", redirect, dst)
    if redirect == ">":
        assert only(segment).raw_targets == (dst,)
    else:
        assert match_segment(segment) == []


# ---------------------------------------------------------------------------
# Property 3: Segment splitting preserves independent segments (task 2.7)
#
# Independent segments joined by any of ;, &&, ||, |, & or a newline come back
# as the same segments, in the same order, and the whole command matches the
# same Pattern_Ids as the segments matched one by one. A separator character
# inside quotes does not split. Command text is synthetic. No filesystem.
# ---------------------------------------------------------------------------

P3_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)

P3_SEPARATORS = [";", "&&", "||", "|", "&", "\n"]

# Words that need no quoting and are never an option or a keyword.
_p3_words = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_", min_size=1, max_size=6).map(
    lambda s: "w" + s
)

# Segments that hold no unquoted separator, no wrapper and no comment, and
# that are already in canonical form (no leading or trailing whitespace).
_p3_benign = st.one_of(
    st.just("echo hello"),
    st.just("pwd"),
    st.just("ls -la"),
    _p3_words.map(lambda w: f"cat {w}"),
    _p3_words.map(lambda w: f"echo hi >> {w}"),
    st.just("git status"),
)

_p3_family = st.one_of(*P2_POSITIVE_BY_FAMILY.values()).map(lambda case: case[0])


@st.composite
def p3_quoted_separator_segment(draw):
    """A segment with a separator inside quotes. It must stay one segment."""
    sep = draw(st.sampled_from(P3_SEPARATORS + [" ; ", " && ", " || ", " | ", " & ", ";;", "|&"]))
    left, right = draw(_p3_words), draw(_p3_words)
    quote = draw(st.sampled_from(["'", '"']))
    inner = f"{left}{sep}{right}"
    form = draw(st.sampled_from(["echo", "echo_pattern_text", "rm"]))
    if form == "echo":
        return f"echo {quote}{inner}{quote}", ()
    if form == "echo_pattern_text":
        return f"echo {quote}{left} {sep} rm -rf {right}{quote}", ()
    return f"rm -rf {quote}{inner}{quote}", (PatternId.RM,)


@st.composite
def p3_segment_lists(draw):
    """Two to five independent segments and one separator between each pair."""
    segments = draw(
        st.lists(
            st.one_of(_p3_benign, _p3_family, p3_quoted_separator_segment().map(lambda c: c[0])),
            min_size=2,
            max_size=5,
        )
    )
    seps = draw(
        st.lists(st.sampled_from(P3_SEPARATORS), min_size=len(segments) - 1, max_size=len(segments) - 1)
    )
    return segments, seps


def _p3_join(segments: list[str], seps: list[str]) -> str:
    # A newline needs no padding. Other separators get a space on both sides.
    text = segments[0]
    for sep, seg in zip(seps, segments[1:]):
        text += f"\n{seg}" if sep == "\n" else f" {sep} {seg}"
    return text


def _p3_expected_ids(segments: list[str]) -> tuple[PatternId, ...]:
    seen: list[PatternId] = []
    for seg in segments:
        for m in match_segment(seg):
            if m.pattern_id not in seen:
                seen.append(m.pattern_id)
    return tuple(seen)


# Feature: reliquary-core, Property 3: Segment splitting preserves independent segments
@P3_SETTINGS
@given(p3_segment_lists())
def test_joined_segments_split_back_to_the_same_segments(case):
    segments, seps = case
    assert split_segments(_p3_join(segments, seps)) == segments


# Feature: reliquary-core, Property 3: Segment splitting preserves independent segments
@P3_SETTINGS
@given(p3_segment_lists())
def test_joined_segments_match_the_same_pattern_ids_as_each_alone(case):
    segments, seps = case
    joined = match_command(_p3_join(segments, seps))
    assert joined.pattern_ids == _p3_expected_ids(segments)
    alone = [m for seg in segments for m in match_segment(seg)]
    assert [m.pattern_id for m in joined.matches] == [m.pattern_id for m in alone]
    assert not joined.tokenize_failed
    assert not joined.parse_failure


# Feature: reliquary-core, Property 3: Segment splitting preserves independent segments
@P3_SETTINGS
@given(st.lists(_p3_family, min_size=2, max_size=4), st.sampled_from(P3_SEPARATORS))
def test_every_separator_kind_splits_destructive_segments(segments, sep):
    joined = _p3_join(segments, [sep] * (len(segments) - 1))
    assert split_segments(joined) == segments
    assert match_command(joined).pattern_ids == _p3_expected_ids(segments)


# Feature: reliquary-core, Property 3: Segment splitting preserves independent segments
@P3_SETTINGS
@given(p3_quoted_separator_segment())
def test_separator_inside_quotes_does_not_split(case):
    segment, expected = case
    assert split_segments(segment) == [segment]
    assert tuple(m.pattern_id for m in match_segment(segment)) == expected
    assert match_command(segment).pattern_ids == expected


# ---------------------------------------------------------------------------
# Property 4: Shell wrapper is transparent to matching (task 2.8)
#
# Running a command through sh, bash or zsh with -c, however the script string
# is quoted, whichever shell path or option cluster is used, and however many
# wrappers are nested, matches the same Pattern_Ids as the command run
# directly. Command text is synthetic. No filesystem.
# ---------------------------------------------------------------------------

import shlex  # noqa: E402

P4_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)


def _p4_single_quote(script: str) -> str:
    return shlex.quote(script)


def _p4_double_quote(script: str) -> str:
    escaped = "".join("\\" + c if c in '"\\$`' else c for c in script)
    return f'"{escaped}"'


_p4_shell_names = st.sampled_from(["sh", "bash", "zsh", "/bin/sh", "/bin/bash", "/usr/bin/zsh"])
_p4_c_options = st.sampled_from(
    ["-c", "-lc", "-ec", "-xc", "-l -c", "-e -c", "-o pipefail -c", "--noprofile -c", "-euc"]
)
_p4_env = st.sampled_from(["", "", "FOO=bar ", "A=1 B=2 "])
_p4_trailing_args = st.sampled_from(["", "", " _", " _ one two"])
_p4_quoters = st.sampled_from([_p4_single_quote, _p4_double_quote])


@st.composite
def p4_wrap_once(draw, script: str) -> str:
    """Wrap one script string in a single sh, bash or zsh -c invocation."""
    quote = draw(_p4_quoters)
    return (
        f"{draw(_p4_env)}{draw(_p4_shell_names)} {draw(_p4_c_options)} "
        f"{quote(script)}{draw(_p4_trailing_args)}"
    )


@st.composite
def p4_wrapped(draw, command: str) -> str:
    """Wrap command in one to three nested -c wrappers."""
    text = command
    for _ in range(draw(st.integers(min_value=1, max_value=3))):
        text = draw(p4_wrap_once(text))
    return text


_p4_benign = st.one_of(
    st.just("echo hello"),
    st.just("pwd"),
    st.just("git status"),
    _p3_words.map(lambda w: f"cat {w}"),
    _p3_words.map(lambda w: f"echo hi >> {w}"),
)

_p4_family = st.one_of(*P2_POSITIVE_BY_FAMILY.values()).map(lambda case: case[0])


@st.composite
def p4_commands(draw):
    """A single or compound command, matching or not, with its text."""
    segments = draw(
        st.lists(
            st.one_of(_p4_family, _p4_benign, P2_NEAR_MISSES, p3_quoted_separator_segment().map(lambda c: c[0])),
            min_size=1,
            max_size=4,
        )
    )
    seps = draw(
        st.lists(st.sampled_from(P3_SEPARATORS), min_size=len(segments) - 1, max_size=len(segments) - 1)
    )
    return _p3_join(segments, seps)


def _p4_ids_and_matches(command: str):
    result = match_command(command)
    return result.pattern_ids, result.matches, result.tokenize_failed, result.parse_failure


# Feature: reliquary-core, Property 4: Shell wrapper is transparent to matching
@P4_SETTINGS
@given(st.data())
def test_wrapped_command_matches_the_same_pattern_ids_as_the_direct_command(data):
    command = data.draw(p4_commands())
    wrapped = data.draw(p4_wrapped(command))
    assert ids(wrapped) == ids(command), wrapped


# Feature: reliquary-core, Property 4: Shell wrapper is transparent to matching
@P4_SETTINGS
@given(st.data())
def test_wrapped_command_gives_the_same_matches_and_no_parse_failure(data):
    command = data.draw(p4_commands())
    wrapped = data.draw(p4_wrapped(command))
    assert _p4_ids_and_matches(wrapped) == _p4_ids_and_matches(command), wrapped
    assert split_segments(wrapped) == split_segments(command), wrapped


# Feature: reliquary-core, Property 4: Shell wrapper is transparent to matching
@P4_SETTINGS
@given(st.data())
def test_wrapper_inside_a_compound_command_is_transparent(data):
    command = data.draw(p4_commands())
    wrapped = data.draw(p4_wrapped(command))
    before = data.draw(st.lists(_p4_benign, max_size=2))
    after = data.draw(st.lists(_p4_benign, max_size=2))
    seps = data.draw(
        st.lists(
            st.sampled_from(P3_SEPARATORS),
            min_size=len(before) + len(after),
            max_size=len(before) + len(after),
        )
    )

    def compose(middle: str) -> str:
        return _p3_join([*before, middle, *after], seps)

    assert ids(compose(wrapped)) == ids(compose(command)), compose(wrapped)


# Feature: reliquary-core, Property 4: Shell wrapper is transparent to matching
@P4_SETTINGS
@given(st.data())
def test_wrapper_around_a_non_matching_command_matches_nothing(data):
    command = data.draw(st.one_of(_p4_benign, P2_NEAR_MISSES))
    wrapped = data.draw(p4_wrapped(command))
    assert ids(wrapped) == ()
    assert not match_command(wrapped).parse_failure


# ---------------------------------------------------------------------------
# Property 5: -C and non-leading cd redirect path resolution (task 2.9)
#
# A git segment with "-C <dir>" options resolves its path operands against
# those directories (each relative one against the one before it, an absolute
# one replacing the base), exactly as if the segment had run with that
# directory as its working directory. A non-leading "cd <dir>" redirects every
# later segment in the same way, and does not touch earlier segments or, when
# it sits inside a sh, bash or zsh -c script, the segments after the script.
# An unresolvable directory makes relative targets unresolvable and leaves
# absolute targets alone. The checks compare detect.py with a small
# independent string model. Command text is synthetic, no filesystem.
# ---------------------------------------------------------------------------

P5_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)

_p5_bases = st.sampled_from(["/ws", "/home/u/proj", "/", "/ws/", "/a/b/c"])
_p5_bases_or_none = st.one_of(_p5_bases, _p5_bases, _p5_bases, st.none())

# Directory operands for cd and git -C: relative, dotted, parent and absolute.
_p5_dirs = st.one_of(
    shell_safe_paths,
    shell_safe_paths.map(lambda p: "./" + p),
    shell_safe_paths.map(lambda p: "../" + p),
    shell_safe_paths.map(lambda p: "/abs/" + p),
    st.sampled_from([".", ".."]),
)
_p5_dir_lists = st.lists(_p5_dirs, min_size=1, max_size=3)

# Target operands: mostly relative, sometimes absolute.
_p5_targets = st.lists(
    st.one_of(shell_safe_paths, shell_safe_paths, shell_safe_paths.map(lambda p: "/abs/" + p)),
    min_size=1,
    max_size=3,
)

_p5_seps = st.sampled_from([" ; ", " && ", " || ", "\n"])
_p5_git_shapes = st.sampled_from(["clean", "checkout", "restore", "stash"])

# Directory tokens that cannot be resolved (Requirement 5.8). "-" and the empty
# operand are only unresolvable for cd, not for git -C.
_p5_bad_cd = st.sampled_from(["$X", "$(pwd)", "`pwd`", "*.d", "${D}", "-", ""])
_p5_bad_git_dir = st.sampled_from(["$X", "$(pwd)", "`pwd`", "*.d", "${D}"])


def _p5_ref_join(cur: str, path: str) -> str:
    if path.startswith("/"):
        return path
    return cur.rstrip("/") + "/" + path


def _p5_ref_dir(base, dirs):
    """Independent model of applying directory tokens in order."""
    cur = base
    for d in dirs:
        if d.startswith("/"):
            cur = d
        elif cur is None:
            return None
        else:
            cur = _p5_ref_join(cur, d)
    return cur


def _p5_ref_targets(directory, raws):
    out = []
    for raw in raws:
        if raw.startswith("/"):
            path = raw
        elif directory is None:
            path = None
        else:
            path = _p5_ref_join(directory, raw)
        out.append(ResolvedTarget(raw, path, False))
    return tuple(out)


def _p5_git_text(shape: str, git_dirs, paths) -> str:
    prefix = "git" + "".join(f" -C {d}" for d in git_dirs)
    joined = " ".join(paths)
    tails = {
        "clean": f"clean -fd {joined}",
        "checkout": f"checkout -- {joined}",
        "restore": f"restore {joined}",
        "stash": f"stash push -u -- {joined}",
    }
    return f"{prefix} {tails[shape]}"


def _p5_rm_text(paths) -> str:
    return "rm -f " + " ".join(paths)


def _p5_cd_text(directory: str) -> str:
    return f"cd {directory}" if directory else "cd"


# Feature: reliquary-core, Property 5: -C and non-leading cd redirect path resolution
@P5_SETTINGS
@given(
    _p5_git_shapes,
    _p5_bases_or_none,
    _p5_dir_lists,
    _p5_targets,
)
def test_git_dash_c_dirs_redirect_target_resolution(shape, base, git_dirs, paths):
    with_c = only(_p5_git_text(shape, git_dirs, paths))
    without_c = only(_p5_git_text(shape, [], paths))
    assert with_c.git_dirs == tuple(git_dirs)
    assert without_c.git_dirs == ()
    assert with_c.raw_targets == without_c.raw_targets == tuple(paths)

    resolved = resolve_match_targets(with_c, base)
    assert resolved == _p5_ref_targets(_p5_ref_dir(base, git_dirs), paths)
    # Same as running the bare segment with the -C directory as its cwd.
    assert resolved == resolve_match_targets(without_c, resolve_dirs(base, git_dirs))


@st.composite
def _p5_cd_command(draw):
    """A command whose target segment follows leading and non-leading cds.

    Returns (text, leading_dirs, non_leading_dirs, target_match, target_paths,
    extra_git_dirs).
    """
    leading = draw(st.one_of(st.just([]), _p5_dir_lists))
    non_leading = draw(st.one_of(st.just([]), _p5_dir_lists))
    head = bool(leading) or draw(st.booleans())
    git_dirs = draw(st.one_of(st.just([]), _p5_dir_lists))
    paths = draw(_p5_targets)
    if draw(st.booleans()):
        target = _p5_rm_text(paths)
        git_dirs = []
    else:
        target = _p5_git_text(draw(_p5_git_shapes), git_dirs, paths)

    text = "".join(f"cd {d} && " for d in leading)
    chunks = [_p5_cd_text(d) for d in non_leading] + [target]
    force_semicolon = False
    if head:
        text += "echo start"
    for i, chunk in enumerate(chunks):
        if i == 0 and not head:
            text += chunk
            force_semicolon = True  # a cd joined by && to the next segment would be leading
        else:
            sep = " ; " if force_semicolon else draw(_p5_seps)
            force_semicolon = False
            text += sep + chunk
    return text, leading, non_leading, only(target), paths, git_dirs, head


# Feature: reliquary-core, Property 5: -C and non-leading cd redirect path resolution
@P5_SETTINGS
@given(_p5_bases_or_none, _p5_cd_command())
def test_non_leading_cds_and_dash_c_redirect_the_target_segment(base, case):
    text, leading, non_leading, match, paths, git_dirs, head = case
    res = resolve_cd_chain(text)
    assert not res.parse_failure
    assert [t.token for t in res.leading] == leading
    assert [t.token for t in res.non_leading] == non_leading
    assert all(t.resolvable for t in res.leading + res.non_leading)
    assert len(res.segments) == len(leading) + int(head) + len(non_leading) + 1

    # Three stages, as hook.py applies them: the Leading_Cd chain gives the
    # Effective_Cwd, the non-leading cds give the segment directory, then any
    # git -C options apply on top. Each stage starts from the previous result,
    # so an unknown directory (None) can be replaced by an absolute one.
    effective = resolve_dirs(base, [t.token for t in res.leading])
    assert effective == _p5_ref_dir(base, leading)

    last = res.segments[-1]
    assert [t.token for t in last.cds] == non_leading
    seg_base = resolve_segment_base(effective, last)
    assert seg_base == _p5_ref_dir(effective, non_leading)

    expected = _p5_ref_targets(_p5_ref_dir(seg_base, git_dirs), paths)
    assert resolve_match_targets(match, seg_base) == expected
    # Same as running the bare segment with the final directory as its cwd.
    final_dir = resolve_dirs(seg_base, git_dirs)
    assert final_dir == _p5_ref_dir(seg_base, git_dirs)
    assert resolve_match_targets(match, seg_base) == resolve_targets(
        final_dir, match.raw_targets
    )


# Feature: reliquary-core, Property 5: -C and non-leading cd redirect path resolution
@P5_SETTINGS
@given(
    _p5_bases_or_none,
    st.lists(_p5_targets.map(_p5_rm_text), max_size=2),
    _p5_dir_lists,
    st.lists(_p5_targets.map(_p5_rm_text), max_size=2),
    st.data(),
)
def test_a_non_leading_cd_affects_only_the_later_segments(base, pre, cds, post, data):
    segments = ["echo start", *pre, *[_p5_cd_text(d) for d in cds], *post]
    text = segments[0]
    for segment in segments[1:]:
        text += data.draw(_p5_seps) + segment
    res = resolve_cd_chain(text)
    assert res.leading == ()
    assert len(res.segments) == len(segments)

    first_cd = 1 + len(pre)
    for index, (segment, seg_cd) in enumerate(zip(segments, res.segments)):
        cds_before = min(max(index - first_cd, 0), len(cds))
        expected_dir = _p5_ref_dir(base, cds[:cds_before])
        assert [t.token for t in seg_cd.cds] == cds[:cds_before], segment
        assert resolve_segment_base(base, seg_cd) == expected_dir, segment
        if segment.startswith("rm "):
            match = only(segment)
            assert resolve_match_targets(
                match, resolve_segment_base(base, seg_cd)
            ) == _p5_ref_targets(expected_dir, match.raw_targets), segment


# Feature: reliquary-core, Property 5: -C and non-leading cd redirect path resolution
@P5_SETTINGS
@given(_p5_bases_or_none, _p5_dirs, _p5_targets, _p5_targets, st.sampled_from(["sh", "bash", "zsh"]))
def test_a_cd_applies_inside_a_wrapper_but_does_not_leak_out_of_it(base, d, inner, outer, shell):
    # An outer cd reaches into the script.
    script = "echo hi ; " + _p5_rm_text(inner)
    text = f"echo start ; cd {d} ; {shell} -c {shlex.quote(script)}"
    res = resolve_cd_chain(text)
    assert len(res.segments) == 4
    inner_cd = res.segments[3]
    assert [t.token for t in inner_cd.cds] == [d]
    assert resolve_match_targets(
        only(_p5_rm_text(inner)), resolve_segment_base(base, inner_cd)
    ) == _p5_ref_targets(_p5_ref_dir(base, [d]), inner)

    # A cd inside the script affects the rest of the script only.
    script = f"cd {d} && {_p5_rm_text(inner)}"
    text = f"{shell} -c {shlex.quote(script)} ; {_p5_rm_text(outer)}"
    res = resolve_cd_chain(text)
    assert [seg.cds for seg in res.segments][0] == ()
    inside, after = res.segments[1], res.segments[2]
    assert [t.token for t in inside.cds] == [d]
    assert resolve_segment_base(base, inside) == _p5_ref_dir(base, [d])
    assert after.cds == ()
    assert resolve_segment_base(base, after) == base
    assert resolve_match_targets(
        only(_p5_rm_text(outer)), resolve_segment_base(base, after)
    ) == _p5_ref_targets(base, outer)


# Feature: reliquary-core, Property 5: -C and non-leading cd redirect path resolution
@P5_SETTINGS
@given(
    _p5_bases_or_none,
    st.lists(_p5_dirs, max_size=2),
    _p5_bad_cd,
    st.lists(_p5_dirs, max_size=2),
    _p5_targets,
)
def test_an_unresolvable_non_leading_cd_unresolves_relative_targets_only(
    base, before, bad, after, paths
):
    cds = [*before, bad, *after]
    text = " ; ".join(["echo start", *map(_p5_cd_text, cds), _p5_rm_text(paths)])
    res = resolve_cd_chain(text)
    bad_tokens = [t for t in res.non_leading if not t.resolvable]
    assert [t.token for t in bad_tokens] == [bad]

    # Segments before the bad cd stay resolvable, later ones do not.
    bad_index = 1 + len(before)
    for index, seg_cd in enumerate(res.segments):
        assert seg_cd.unresolvable is (index > bad_index)

    last = res.segments[-1]
    assert last.unresolvable is True
    assert resolve_segment_base(base, last) is None
    resolved = resolve_match_targets(only(_p5_rm_text(paths)), None)
    assert resolved == tuple(
        ResolvedTarget(p, p if p.startswith("/") else None, False) for p in paths
    )


# Feature: reliquary-core, Property 5: -C and non-leading cd redirect path resolution
@P5_SETTINGS
@given(
    _p5_git_shapes,
    _p5_bases_or_none,
    st.lists(_p5_dirs, max_size=2),
    _p5_bad_git_dir,
    st.lists(_p5_dirs, max_size=2),
    _p5_targets,
)
def test_an_unresolvable_dash_c_dir_unresolves_relative_targets_only(
    shape, base, before, bad, after, paths
):
    match = only(_p5_git_text(shape, [*before, bad, *after], paths))
    assert match.git_dirs == (*before, bad, *after)
    assert resolve_match_targets(match, base) == tuple(
        ResolvedTarget(p, p if p.startswith("/") else None, False) for p in paths
    )


# ---------------------------------------------------------------------------
# Property 6: All matched patterns in a command are reported (task 2.10)
#
# For a compound command built from any subset of the nine families, with
# repeats and non-matching segments mixed in, match_command reports every
# distinct Pattern_Id present, each once, in first-seen order. The per-segment
# matches and the pattern_ids tuple stay consistent. Command text is synthetic.
# No filesystem.
# ---------------------------------------------------------------------------

P6_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)


def _p6_dedupe(items):
    seen = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return tuple(seen)


@st.composite
def p6_compound(draw):
    """A compound command made of family segments (repeats allowed) and benign ones.

    Returns (command text, ids of the family segments in order, segment count).
    """
    parts: list[tuple[str, PatternId | None]] = []
    count = draw(st.integers(min_value=1, max_value=7))
    for _ in range(count):
        if draw(st.integers(min_value=0, max_value=3)) == 0:
            parts.append((draw(_p3_benign), None))
        else:
            family = draw(st.sampled_from(list(PatternId)))
            segment, expected = draw(P2_POSITIVE_BY_FAMILY[family])
            assert expected is family
            parts.append((segment, family))
    seps = draw(
        st.lists(st.sampled_from(P3_SEPARATORS), min_size=len(parts) - 1, max_size=len(parts) - 1)
    )
    text = _p3_join([p[0] for p in parts], seps)
    return text, [p[1] for p in parts if p[1] is not None]


def _p6_check_consistency(result, expected_ids):
    # Every distinct Pattern_Id present is reported, once, in first-seen order.
    assert result.pattern_ids == _p6_dedupe(expected_ids)
    assert len(set(result.pattern_ids)) == len(result.pattern_ids)
    # matches and pattern_ids agree with each other.
    assert [m.pattern_id for m in result.matches] == list(expected_ids)
    assert result.pattern_ids == _p6_dedupe(m.pattern_id for m in result.matches)
    assert {m.pattern_id for m in result.matches} == set(result.pattern_ids)
    assert not result.tokenize_failed
    assert not result.parse_failure


# Feature: reliquary-core, Property 6: All matched patterns in a command are reported
@P6_SETTINGS
@given(p6_compound())
def test_compound_command_reports_every_distinct_pattern_id_once_in_first_seen_order(case):
    text, expected = case
    _p6_check_consistency(match_command(text), expected)


# Feature: reliquary-core, Property 6: All matched patterns in a command are reported
@P6_SETTINGS
@given(
    st.lists(st.sampled_from(list(PatternId)), min_size=1, max_size=9, unique=True),
    st.data(),
)
def test_any_subset_of_families_in_any_order_is_reported_in_that_order(families, data):
    segments = [data.draw(P2_POSITIVE_BY_FAMILY[f])[0] for f in families]
    seps = data.draw(
        st.lists(st.sampled_from(P3_SEPARATORS), min_size=len(segments) - 1, max_size=len(segments) - 1)
    )
    result = match_command(_p3_join(segments, seps))
    assert result.pattern_ids == tuple(families)
    _p6_check_consistency(result, families)


# Feature: reliquary-core, Property 6: All matched patterns in a command are reported
@P6_SETTINGS
@given(st.data(), st.sampled_from(list(PatternId)), st.integers(min_value=2, max_value=4))
def test_repeated_family_is_reported_once_but_every_segment_still_matches(data, family, times):
    segments = [data.draw(P2_POSITIVE_BY_FAMILY[family])[0] for _ in range(times)]
    seps = data.draw(
        st.lists(st.sampled_from(P3_SEPARATORS), min_size=times - 1, max_size=times - 1)
    )
    result = match_command(_p3_join(segments, seps))
    assert result.pattern_ids == (family,)
    assert len(result.matches) == times
    _p6_check_consistency(result, [family] * times)


# Feature: reliquary-core, Property 6: All matched patterns in a command are reported
@P6_SETTINGS
@given(p6_compound(), st.sampled_from(["sh", "bash", "zsh"]))
def test_wrapped_compound_command_reports_the_same_pattern_ids(case, shell):
    text, expected = case
    _p6_check_consistency(match_command(f"{shell} -c {shlex.quote(text)}"), expected)


# ---------------------------------------------------------------------------
# Property 7: Untokenizable but pattern-looking command text is flagged
# (task 2.11)
# ---------------------------------------------------------------------------

P7_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)

P7_KEYWORDS = ("git", "rm", "mv", "find")
# Words with no quote, backslash, operator, hyphen or slash, so that a word is
# a keyword only when it is exactly one of P7_KEYWORDS.
P7_PLAIN_WORD = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789_.", min_size=1, max_size=8
).filter(lambda w: w not in P7_KEYWORDS)
P7_PLAIN_WORDS = st.lists(P7_PLAIN_WORD, min_size=0, max_size=5)
P7_KEYWORD_WORD = st.builds(
    lambda prefix, kw: prefix + kw,
    st.sampled_from(["", "", "/usr/bin/", "./", "/bin/"]),
    st.sampled_from(P7_KEYWORDS),
)
# Endings that the tokenizer cannot parse: an unterminated quote or a
# trailing backslash.
P7_BAD_ENDING = st.sampled_from([" '", ' "', " 'x y", ' "x y', " \\", "\\"])


@st.composite
def p7_with_keyword(draw):
    """Unparsable text that contains a word beginning a supported pattern."""
    before = draw(P7_PLAIN_WORDS)
    after = draw(P7_PLAIN_WORDS)
    keyword = draw(P7_KEYWORD_WORD)
    ending = draw(P7_BAD_ENDING)
    return " ".join([*before, keyword, *after]) + ending


@st.composite
def p7_keyword_inside_unbalanced_quote(draw):
    """The keyword sits after the opening quote that never closes."""
    before = draw(P7_PLAIN_WORDS)
    quote = draw(st.sampled_from(["'", '"']))
    keyword = draw(P7_KEYWORD_WORD)
    after = draw(P7_PLAIN_WORDS)
    return " ".join(before) + f" {quote}" + " ".join([keyword, *after])


@st.composite
def p7_without_keyword(draw):
    """Unparsable text with no word that begins a supported pattern."""
    words = draw(P7_PLAIN_WORDS)
    return " ".join(words) + draw(P7_BAD_ENDING)


@st.composite
def p7_clean(draw):
    """Tokenizable text, with or without keywords and balanced quotes."""
    words = draw(
        st.lists(
            st.one_of(
                P7_PLAIN_WORD,
                P7_KEYWORD_WORD,
                P7_PLAIN_WORD.map(lambda w: f"'{w}'"),
                P7_PLAIN_WORD.map(lambda w: f'"{w}"'),
                st.sampled_from(P7_KEYWORDS).map(lambda w: f'"{w} x"'),
            ),
            min_size=0,
            max_size=6,
        )
    )
    return " ".join(words)


# Feature: reliquary-core, Property 7: Untokenizable but pattern-looking command text is flagged
@P7_SETTINGS
@given(p7_with_keyword())
def test_untokenizable_text_with_a_pattern_word_sets_parse_failure(text):
    assert tokenize(text).parse_failure
    result = match_command(text)
    assert result.tokenize_failed
    assert result.parse_failure


# Feature: reliquary-core, Property 7: Untokenizable but pattern-looking command text is flagged
@P7_SETTINGS
@given(p7_keyword_inside_unbalanced_quote())
def test_pattern_word_after_an_unclosed_quote_still_sets_parse_failure(text):
    result = match_command(text)
    assert result.tokenize_failed
    assert result.parse_failure


# Feature: reliquary-core, Property 7: Untokenizable but pattern-looking command text is flagged
@P7_SETTINGS
@given(p7_without_keyword())
def test_untokenizable_text_without_a_pattern_word_only_sets_tokenize_failed(text):
    result = match_command(text)
    assert result.tokenize_failed
    assert not result.parse_failure
    assert result.pattern_ids == ()


# Feature: reliquary-core, Property 7: Untokenizable but pattern-looking command text is flagged
@P7_SETTINGS
@given(p7_clean())
def test_clean_text_sets_neither_failure_flag(text):
    result = match_command(text)
    assert not result.tokenize_failed
    assert not result.parse_failure


# Feature: reliquary-core, Property 7: Untokenizable but pattern-looking command text is flagged
@P7_SETTINGS
@given(st.text(max_size=80))
def test_parse_failure_is_tokenize_failed_and_a_pattern_word_for_any_text(text):
    result = match_command(text)
    assert result.parse_failure == (result.tokenize_failed and mentions_pattern_keyword(text))
    if result.parse_failure:
        assert result.tokenize_failed


# Feature: reliquary-core, Property 7: Untokenizable but pattern-looking command text is flagged
@P7_SETTINGS
@given(
    st.sampled_from(["sh", "bash", "zsh"]),
    P7_KEYWORD_WORD,
    P7_PLAIN_WORDS,
    st.sampled_from(["'oops", "\\"]),
)
def test_unparsable_wrapped_script_with_a_pattern_word_sets_parse_failure(
    shell, keyword, words, bad_tail
):
    script = " ".join([keyword, *words]) + " " + bad_tail
    result = match_command(f'{shell} -c "{script}"' if bad_tail != "\\" else f"{shell} -c '{script}'")
    assert result.tokenize_failed
    assert result.parse_failure


# ---------------------------------------------------------------------------
# Property 8: Unresolvable directory and target tokens are classified
# consistently (task 2.12)
#
# One shared rule (is_unresolvable_token, built from has_dynamic_expansion and
# is_glob) must classify a token the same way whether it is a Leading_Cd
# directory, a non-leading cd directory or an Explicit_Target. Plain paths,
# including "~" and absolute paths, stay resolvable. The cd operand "-" and a
# cd with no operand are unresolvable, but that is a cd rule: "-" is an
# ordinary file name as an rm operand.
# ---------------------------------------------------------------------------

P8_SETTINGS = settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)

P8_BASE = "/ws/base"

P8_NAME = st.from_regex(r"[a-z][a-z0-9_.]{0,6}", fullmatch=True)
P8_PLAIN_PATH = st.builds(
    lambda prefix, names: prefix + "/".join(names),
    st.sampled_from(["", "/", "~/", "./", "../"]),
    st.lists(P8_NAME, min_size=1, max_size=3),
)
P8_PLAIN = st.one_of(P8_PLAIN_PATH, st.just("~"))

P8_DYNAMIC_FRAGMENTS = ("$HOME", "${x}", "$1", "$?", "$(date)", "`date`", "{a,b}", "{1..3}")
P8_GLOB_FRAGMENTS = ("*", "?", "[ab]")
P8_SUFFIX = st.from_regex(r"[a-z0-9_]{0,4}", fullmatch=True)


def _p8_with_fragment(fragments):
    return st.builds(
        lambda prefix, frag, suffix: prefix + frag + suffix,
        st.sampled_from(["", "x", "dir/", "/abs/", "~/"]),
        st.sampled_from(fragments),
        P8_SUFFIX,
    )


P8_DYNAMIC = _p8_with_fragment(P8_DYNAMIC_FRAGMENTS)
P8_GLOB = _p8_with_fragment(P8_GLOB_FRAGMENTS)
P8_UNRESOLVABLE = st.one_of(P8_DYNAMIC, P8_GLOB)
P8_ANY = st.one_of(P8_PLAIN, P8_UNRESOLVABLE)
P8_QUOTE = st.sampled_from(["", "'", '"'])


def p8_target_unresolvable(token: str) -> bool:
    """Whether an Explicit_Target token counts as unresolvable after resolution."""
    (resolved,) = resolve_targets(P8_BASE, [token])
    return resolved.path is None or resolved.glob


def p8_leading_cd(token: str, quote: str) -> CdToken:
    result = resolve_cd_chain(f"cd {quote}{token}{quote} && rm victim")
    assert not result.parse_failure
    assert len(result.leading) == 1
    assert result.non_leading == ()
    return result.leading[0]


def p8_non_leading_cd(token: str, quote: str) -> CdToken:
    result = resolve_cd_chain(f"true; cd {quote}{token}{quote}; rm victim")
    assert not result.parse_failure
    assert result.leading == ()
    assert len(result.non_leading) == 1
    return result.non_leading[0]


def p8_rm_target(token: str, quote: str) -> str:
    match = only(f"rm {quote}{token}{quote}")
    assert match.pattern_id == PatternId.RM
    assert len(match.raw_targets) == 1
    return match.raw_targets[0]


# Feature: reliquary-core, Property 8: Unresolvable directory and target tokens are classified consistently
@P8_SETTINGS
@given(P8_PLAIN)
def test_plain_tokens_are_resolvable_everywhere(token):
    assert not is_unresolvable_token(token)
    assert not has_dynamic_expansion(token)
    assert not is_glob(token)
    assert not p8_target_unresolvable(token)
    assert p8_leading_cd(token, "").resolvable
    assert p8_non_leading_cd(token, "").resolvable


# Feature: reliquary-core, Property 8: Unresolvable directory and target tokens are classified consistently
@P8_SETTINGS
@given(P8_DYNAMIC)
def test_variable_substitution_and_brace_tokens_are_unresolvable(token):
    assert has_dynamic_expansion(token)
    assert is_unresolvable_token(token)


# Feature: reliquary-core, Property 8: Unresolvable directory and target tokens are classified consistently
@P8_SETTINGS
@given(P8_GLOB)
def test_glob_tokens_are_unresolvable(token):
    assert is_glob(token)
    assert is_unresolvable_token(token)


# Feature: reliquary-core, Property 8: Unresolvable directory and target tokens are classified consistently
@P8_SETTINGS
@given(P8_ANY, P8_QUOTE)
def test_leading_cd_non_leading_cd_and_target_agree_with_the_shared_rule(token, quote):
    expected = is_unresolvable_token(token)
    assert p8_leading_cd(token, quote).resolvable == (not expected)
    assert p8_non_leading_cd(token, quote).resolvable == (not expected)
    assert p8_target_unresolvable(p8_rm_target(token, quote)) == expected


# Feature: reliquary-core, Property 8: Unresolvable directory and target tokens are classified consistently
@P8_SETTINGS
@given(P8_ANY, P8_QUOTE)
def test_the_cd_token_text_is_the_token_as_written(token, quote):
    assert p8_leading_cd(token, quote).token == token
    assert p8_non_leading_cd(token, quote).token == token
    assert p8_rm_target(token, quote) == token


# Feature: reliquary-core, Property 8: Unresolvable directory and target tokens are classified consistently
@P8_SETTINGS
@given(P8_ANY)
def test_later_segment_base_is_unresolvable_exactly_when_the_cd_token_is(token):
    # Requirement 5.8: a non-leading cd that cannot be resolved makes the
    # relative targets of later segments unresolvable.
    result = resolve_cd_chain(f"true; cd {token}; rm victim")
    segment = result.segments[-1]
    expected = is_unresolvable_token(token)
    assert segment.unresolvable == expected
    base = resolve_segment_base(P8_BASE, segment)
    assert (base is None) == expected
    match = only("rm victim")
    (target,) = resolve_match_targets(match, base)
    assert (target.path is None) == expected


# Feature: reliquary-core, Property 8: Unresolvable directory and target tokens are classified consistently
@P8_SETTINGS
@given(st.sampled_from(["", "-"]), P8_QUOTE)
def test_cd_without_operand_or_with_dash_is_unresolvable_in_both_positions(operand, quote):
    text = "" if operand == "" else f"{quote}{operand}{quote}"
    leading = resolve_cd_chain(f"cd {text} && rm victim")
    assert len(leading.leading) == 1
    assert not leading.leading[0].resolvable
    non_leading = resolve_cd_chain(f"true; cd {text}; rm victim")
    assert len(non_leading.non_leading) == 1
    assert not non_leading.non_leading[0].resolvable
    assert non_leading.segments[-1].unresolvable


# Feature: reliquary-core, Property 8: Unresolvable directory and target tokens are classified consistently
@P8_SETTINGS
@given(st.one_of(st.none(), st.just(""), st.integers(), st.binary(max_size=8)))
def test_missing_empty_or_non_string_tokens_are_unresolvable(token):
    assert is_unresolvable_token(token)  # type: ignore[arg-type]


def test_dash_is_a_cd_only_rule_and_stays_a_plain_rm_operand():
    assert not is_unresolvable_token("-")
    assert only("rm -- -").raw_targets == ("-",)
    assert not p8_target_unresolvable("-")
    assert not resolve_cd_chain("cd - && rm victim").leading[0].resolvable
