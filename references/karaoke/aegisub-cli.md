# `aegisub-cli`: Running Automation Macros for Agent ASS Manipulation

Read this when leveraging community Lua/MoonScript scripts for typesetting, tag editing, karaoke, timing, or batch operations. Facts below reflect upstream code and repository state audited on **2026-10-16**; re-check commits/binaries when reusing later. The CLI does not replace editorial judgment or visual QC—it executes the exact registered macro, writes a new `.ass`, and the agent diffs and renders per project contract.

## Evidence-Based Upstream Selection

| Repo | Last Observed Commit | Real Changes vs. Upstream | Agent Takeaway |
|---|---|---|---|
| [Myaamori/aegisub-cli](https://github.com/Myaamori/aegisub-cli) | 2020-11-14 | Core CLI, examples, Windows binary; `pushed_at` 2020 despite newer GitHub `updated_at`. | Canonical semantics; does not build out of the box with modern Meson/Boost. |
| [HengXin666/aegisub-cli](https://github.com/HengXin666/aegisub-cli) | 2025-08-20 | Boost Phoenix includes, C++20, moved `luabins` out of `subprojects`; `src/main.cpp` only adds includes. | Viable Linux self-build candidate; Automation logic unchanged from upstream. |
| [boydaihungst/aegisub-cli](https://github.com/boydaihungst/aegisub-cli) | 2025-08-22 | Fork of HengXin adding Linux/release CI workflow. Windows job commented out; no workflow runs or release assets at audit time. | A CI file does not prove a runnable binary; verify build/runtime separately. |
| [kalterBebapKacke/aegisub-cli](https://github.com/kalterBebapKacke/aegisub-cli) | 2025-12-29 | Dockerfile and `fs.cpp`/logger patches during image build; `src/main.cpp` hash identical to upstream. | Packaging recipe, not a new CLI engine. Audit Dockerfile first: downloads DependencyControl and runs macro install with `|| true`. |
| [marcelocastrobarbosa](https://github.com/marcelocastrobarbosa/aegisub-cli), [scrpr](https://github.com/scrpr/aegisub-cli) | 2023/2024 | macOS/Docker build workarounds; no CLI feature development. | Consult only if hitting those exact platform issues. |

Two 2026 forks ([dylei](https://github.com/dylei/aegisub-cli) and [LightArrowsEXE](https://github.com/LightArrowsEXE/aegisub-cli)) still point to the 2020 upstream commit; fork creation date does not imply active maintenance. **No public fork actively maintains the CLI core.** Choose builds by real code diffs and local build/test outcomes, not `updated_at`, release titles, or star counts. [Upstream Meson issue](https://github.com/Myaamori/aegisub-cli/issues/4), [Apple arm64 issue](https://github.com/Myaamori/aegisub-cli/issues/5).

## Internals & Support Boundaries from Source

`src/main.cpp` loads ASS → optional video/timecodes/keyframes → builds selection → loads each `--automation` script → invokes the command matching the **exact registered macro name** → saves output. Sources: [main.cpp](https://github.com/Myaamori/aegisub-cli/blob/master/src/main.cpp), [command.cpp](https://github.com/Myaamori/aegisub-cli/blob/master/src/command/command.cpp), [auto4_lua.cpp](https://github.com/Myaamori/aegisub-cli/blob/master/src/auto4_lua.cpp).

- Only scripts passed via `--automation` are loaded for that invocation (absolute path, relative path, or basename in configured autoload dir). You must pass the exact macro name registered via `aegisub.register_macro`/DependencyControl, including any `/` slashes. `script_name`, filenames, and export filter names are not macro names.
- The CLI invokes `cmd::call` for macros/commands—**it does not run export filters**. For example, stock Karaoke Templater registers macro `Apply karaoke template` and filter `Karaoke template`; passing the filter name fails ([upstream issue](https://github.com/Myaamori/aegisub-cli/issues/1)). Inspect the `.lua` registration before calling.
- `--selected-lines` expects **0-based event indices** (`0-5,10`), neither physical file line numbers nor Lua's 1-based `subs[i]`. Omitting selection or passing empty selects **all events**; out-of-range indices may fall back to the active line. Recompute indices after any macro that inserts, deletes, or sorts events. `--active-line` is also 0-based.
- `--dialog` can be repeated to queue responses in dialog order; JSON carries 0-based `button` and control-name `values`. Read the script (or log `--loglevel 4`) to confirm button/control names—never assume button `0` is OK. Missing dialog responses return Cancel, and the process may still exit 0 and save an unchanged output. [auto4_lua_progresssink.cpp](https://github.com/Myaamori/aegisub-cli/blob/master/src/auto4_lua_progresssink.cpp).
- `--file` can be repeated for open/save dialogs (multiple files per dialog separated by `|`). CLI returns supplied paths or `nil`; `must_exist` and `prompt_overwrite` are ignored. Pre-check input/output paths yourself; Lua scripts may perform side-effect I/O outside `<output.ass>`.
- `--video`, `--timecodes`, and `--keyframes` supply context to video-aware macros without auto-fixing timing/tracking. Scripts relying on GUI widgets, external libraries, DependencyControl, external binaries, or newer Aegisub APIs may fail—read headers/dependencies and test in isolation.
- Even when loading `.lua` files, the compiled CLI requires `moonscript` in the Automation include path: `libaegisub/lua/script_reader.cpp::Install` loads it before reading scripts. On `module 'moonscript' not found`, inspect `Path/Automation/Include`, `?data/automation/include`, and `?user/automation/include` rather than blaming the macro. [script_reader.cpp](https://github.com/Myaamori/aegisub-cli/blob/master/libaegisub/lua/script_reader.cpp).

### Verified Linux Test (2026-10-16)

Built HengXin666 commit `e15691676` on Ubuntu 24.04 / GCC 13 / Meson 1.3.2 with Boost `program_options`/`readline` and prefix pointing to the Automation include dir containing `moonscript.lua` (`/usr/local/share/aegisub` on the test host). The initial default-prefix build (`/usr/share/aegisub`) **failed to load any Lua script** due to missing MoonScript; rebuilding with the right prefix fixed macro execution. Treat this as a host-specific observation, not a universal binary guarantee.

Tested on a 2-event temp ASS with bundled Aegisub macro:

```bash
aegisub-cli --automation /usr/local/share/aegisub/automation/autoload/strip-tags.lua \
  --selected-lines 0 input-tags.ass output-tags.ass 'Strip tags'
```

Result: `\bord2` on event 0 stripped; `\bord3` on event 1 untouched; exit 0. Custom dialog macro test: `--dialog '{"button":0,"values":{"marker":"DIALOG-OK"}}'` updated event 0; **omitting `--dialog` still exited 0 while leaving both events unchanged**. On headless hosts without `DISPLAY`, wxGTK emitted shutdown warnings despite valid output—always judge by file existence and field diffs, not logs or exit codes alone.

Stock `Apply karaoke template` on a 1-cue/2-`\k` fixture progressed through steps then aborted in `GtkStyleContext` without `DISPLAY`, **producing no output**. Thus the CLI is verified for pure-ASS macros above, but unverified headless for stock Templater on this host. Macros touching text metrics or GUI require a matching display/font environment; never treat progress logs or registration as proof of completion.

## Safe Copy-First Execution Procedure

1. Check `aegisub-cli --help`, binary path, commit/fork, platform, and libraries; inspect the script for macro vs. filter registration, exact macro name, `require`/DependencyControl, dialog/file calls, video APIs, and any file/network I/O. Populate modules in an isolated test include dir—never auto-install unknown dependencies into the user's live Aegisub profile.
2. Lock input SHA-256; write to a separate candidate file and test on a small representative slice:
   ```bash
   aegisub-cli --automation /path/to/script.lua --selected-lines 0-5 \
     --dialog '{"button":0,"values":{"control_name":"value"}}' \
     input.ass candidate.ass 'Exact registered macro name'
   ```
   Omit `--dialog` when unused; pass `--file` only if the script invokes open/save dialogs.
3. Verify exit code, output file existence, and exact field/structure diff. Exit 0 alone proves nothing—verify event counts, notes, and locked fields. Render stills on real footage for visual effects. Never re-run non-idempotent macros on their own output.
4. Before replacing a file open in Aegisub, re-verify its hash. Isolate macros capable of spawning external binaries or downloading modules; `<output.ass>` does not sandbox Lua side effects.

## Script Compatibility Matrix

| Script Pattern | CLI-Compatible? | What the Agent Must Verify |
|---|---|---|
| Pure `subs, sel, act` macro | Usually yes | Exact selection, field scope, separate source/output. |
| Macro with `aegisub.dialog.display` | Yes if responses are queued accurately | Control names, button index, dialog count, Cancel branch. |
| Macro with open/save dialogs | Yes with `--file` | Real paths and side effects outside output. |
| Video/timecodes/keyframes macro | Conditional | Matching video build, PTS/context, visual verification. |
| Export filter without macro | Not directly via this CLI | Find an equivalent macro or export in Aegisub; never guess filter names. |
| GUI / DependencyControl / external binary macro | Unknown up front | Inspect code/dependencies and test isolated; never assume universal CLI support. |

[Akatsumekusa Aegisub Scripts](https://github.com/Akatmks/Akatsumekusa-Aegisub-Scripts) illustrates real-world variety: `aka.99PercentTags.lua` registers multiple macros and dialogs, `aka.dupe-and-not-comment.lua` depends on DependencyControl despite short logic, and several macros open/save files. Always read each script's registrations and `require`s rather than guessing from pack names.
