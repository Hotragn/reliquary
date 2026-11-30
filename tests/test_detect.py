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
