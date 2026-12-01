---
name: install-hook
description: Install and check the Reliquary capture hook, which records files a destructive shell command could destroy before it runs. Use when the user asks to set up, install, check or repair Reliquary's hook, or when no graves appear after a destructive command ran.
---

# Install the Reliquary hook

The hook is what creates graves. A Kiro power cannot ship hooks, so the hook must be installed
with the `reliquary` command. This power ships only the MCP server and the recovery skill.

## Prerequisite

The `reliquary` package must be importable by `python3`. Install it with `pip install reliquary`,
or with `pip install -e <path to a Reliquary checkout>` for a local copy. The MCP server in this
power runs `python3 -m reliquary.mcp_server`, so it needs the same package.

## Run the install

Run this from the project root:

```
python3 -m reliquary install
```

The default scope is `workspace`. Use `--scope global` to install for every workspace.

## What it writes

Workspace scope writes two files under the current project:

- `.kiro/hooks/reliquary.json`: a hook named `reliquary-capture`. It runs on `PreToolUse` for the
  `execute_bash` tool and runs `python -m reliquary.hook` with the absolute path of the Python
  interpreter that ran the install.
- `.kiro/settings/mcp.json`: an `mcpServers.reliquary` entry that runs `reliquary.mcp_server`.

Global scope writes the same two files under `~/.kiro/`.

Existing settings are kept. Other hooks and MCP servers in those files stay as they are. Running
the install again changes nothing and reports `unchanged`. If an existing file is not valid JSON,
the install writes nothing and names the file.

## Check it

1. Run `python3 -m reliquary install` again. Both files should print `unchanged`.
2. Open `.kiro/hooks/reliquary.json` and confirm the hook name, `PreToolUse` and `execute_bash`.
3. Run a destructive command in a scratch git repo the user has agreed to use, then call
   `list_graves` for that workspace. A new grave should appear.

The hook never blocks a command and never prints file contents. It writes nothing that the agent
sees, so `list_graves` is the only place to confirm capture.

## Notes

- Install at one scope only. Hooks at both scopes may both run for the same command.
- A custom agent that declares its own Reliquary hook runs that hook in addition to these files.
  Check for duplicate graves if an agent and a workspace install are both in use.
- Reliquary was tested on kiro-cli 3.8.0 (V3) on Linux only.
