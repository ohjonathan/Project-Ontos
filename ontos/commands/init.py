"""Ontos project initialization command."""
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple
import sys

from ontos.commands.map import map_path_problem, outside_project_message
from ontos.core.config import default_config, ConfigError
from ontos.core.git import find_hooks_folder
from ontos.core.paths import is_inside
from ontos.io.config import save_project_config, config_exists

# Explicit marker for hook detection
ONTOS_HOOK_MARKER = "# ontos-managed-hook"


@dataclass
class InitOptions:
    """Configuration for init command."""
    path: Path = None
    force: bool = False
    interactive: bool = False  # Reserved for v3.1
    skip_hooks: bool = False
    yes: bool = False
    scaffold: bool = False      # Force scaffold without prompt
    no_scaffold: bool = False   # Suppress scaffold prompt entirely
    json_output: bool = False


def _confirm_hooks(options: InitOptions, hooks_dir: Path) -> bool:
    """Confirm hook installation with user in TTY contexts.

    Returns:
        True if hooks should be installed, False otherwise.

    Raises:
        KeyboardInterrupt: If user presses Ctrl+C (aborts entire init)

    Behavioral matrix:
        skip_hooks=True  -> False (user explicitly skipped)
        yes=True         -> True  (non-interactive mode)
        non-TTY          -> True  (CI/scripts proceed)
        TTY              -> prompt user
    """
    if options.skip_hooks:
        return False  # User explicitly skipped
    if options.yes or options.json_output:
        return True   # Non-interactive mode
    if not sys.stdin.isatty():
        return True   # Non-TTY: proceed (CI/scripts)

    # Print preflight message
    print("\nGit hooks to be installed:")
    print("  - pre-commit: Validates documentation before commits")
    print("  - pre-push: Ensures context map exists before push")
    print(f"\nHooks location: {hooks_dir}")
    print("Use --skip-hooks to skip installation.\n")

    try:
        response = input("Install git hooks? [Y/n] ").strip().lower()
        return response in ('', 'y', 'yes')
    except EOFError:
        print("\nSkipping hooks.")
        return False
    except KeyboardInterrupt:
        print("\nAborted.")
        raise  # Re-raise to abort init entirely


def _prompt_scaffold(project_root: Path, config, options: InitOptions):
    """Prompt user to scaffold untagged markdown files during init.

    Returns:
        List[Path] of directories to scaffold, or None to skip.

    Behavioral matrix:
        no_scaffold=True     -> None (skip)
        scaffold=True        -> [docs_dir] (force, docs scope)
        non-TTY              -> None (skip silently)
            Rationale: hooks proceed in non-TTY because they add new files.
            Scaffold modifies existing files, requiring explicit opt-in.
        TTY, 0 untagged      -> None (no prompt)
        TTY, N untagged      -> prompt user for confirmation + scope
    """
    from typing import List

    # Short-circuit on flags
    if options.no_scaffold:
        return None

    if options.json_output and not options.scaffold:
        return None

    docs_path = project_root / config.paths.docs_dir

    if options.scaffold:
        return [docs_path]

    # Non-TTY: skip silently
    if not sys.stdin.isatty():
        return None

    # Detect untagged files in ENTIRE repo (X-H1)
    try:
        from ontos.commands.scaffold import find_untagged_files
        all_untagged = find_untagged_files(paths=[project_root], root=project_root)
    except Exception:
        return None

    if not all_untagged:
        return None

    total_count = len(all_untagged)

    # Prompt for confirmation with total repo count
    print(f"\nFound {total_count} untagged markdown file(s).")
    print("Scaffold adds YAML headers to identify each file.")
    try:
        response = input("Would you like to scaffold them? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return None

    if response not in ('y', 'yes'):
        return None

    # Prompt for scope
    print(f"\nWhere should we scan?")
    print(f"  (1) {config.paths.docs_dir}/ directory only")
    print("  (2) Entire repository (excludes node_modules, .venv, etc.)")
    print("  (3) Custom path")

    try:
        choice = input("Choice [1]: ").strip()
    except (EOFError, KeyboardInterrupt):
        return None

    selected_paths = []
    if choice == '2':
        selected_paths = [project_root]
    elif choice == '3':
        try:
            custom_input = input("Path (relative to project root): ").strip()
        except (EOFError, KeyboardInterrupt):
            return None

        if not custom_input:
            selected_paths = [docs_path]
        else:
            custom_path = Path(custom_input)
            if not custom_path.is_absolute():
                custom_path = project_root / custom_path
            resolved = custom_path.resolve()

            # Path escape guard (B2)
            if not resolved.is_relative_to(project_root.resolve()):
                print("Error: Path must be within project root.", file=sys.stderr)
                return None

            if not resolved.exists():
                print(f"Error: Path '{custom_input}' does not exist.", file=sys.stderr)
                return None
            selected_paths = [resolved]
    else:  # Choice 1 or empty/invalid
        if choice not in ('1', '', '2', '3'):
            print("Invalid choice, using docs/ directory.", file=sys.stderr)
        selected_paths = [docs_path]

    # Large file count warning (X-H2) - Move to after scope selection
    try:
        scope_untagged = find_untagged_files(paths=selected_paths, root=project_root)
        scope_count = len(scope_untagged)
        if scope_count > 50:
            print(f"\nNote: {scope_count} files will be scaffolded. This may take a moment.", file=sys.stderr)
        elif choice == '2' and scope_count != total_count:
            # Re-count if somehow find_untagged_files(project_root) differ from
            # subsequent call, but generally they should match.
            pass
    except Exception:
        pass

    return selected_paths


def _run_scaffold(project_root: Path, paths, *, quiet: bool = False) -> None:
    """Run scaffold on given paths during init. Non-fatal on failure.

    Matches the non-fatal pattern of _generate_agents_file().
    Note: Scaffold writes persist even if init is subsequently aborted.
    """
    try:
        from ontos.commands.scaffold import ScaffoldOptions, _run_scaffold_command

        options = ScaffoldOptions(
            paths=paths,
            apply=True,
            dry_run=False,
            quiet=True,
            repo_root=project_root,
        )
        exit_code, message = _run_scaffold_command(options)

        if exit_code == 0 and not quiet:
            print("   Scaffold complete.", file=sys.stderr)
        elif exit_code != 0 and not quiet:
            print(f"Warning: Scaffold completed with errors: {message}", file=sys.stderr)
            for failure in options.runtime_failures:
                print(f"   {failure.splitlines()[0]}", file=sys.stderr)
    except Exception as e:
        if not quiet:
            print(f"Warning: Could not run scaffold: {e}", file=sys.stderr)


def _run_init_command(options: InitOptions) -> Tuple[int, str]:
    """
    Initialize a new Ontos project.

    Returns:
        Tuple of (exit_code, message)

    Exit Codes:
        0: Success
        1: Already initialized (use --force)
        2: Not a git repository
        3: Hooks not installed: there are others, or their folder is a custom one
    """
    project_root = options.path or Path.cwd()

    # 1. Check if already initialized
    config_path = project_root / ".ontos.toml"
    if config_path.exists() and not options.force:
        return 0, "Already initialized. Use --force to reinitialize."

    # A project can contain links, so check where each path really is.
    config = default_config()
    dirs = [
        config.paths.docs_dir,
        config.paths.logs_dir,
        f"{config.paths.docs_dir}/kernel",
        f"{config.paths.docs_dir}/strategy",
        f"{config.paths.docs_dir}/product",
        f"{config.paths.docs_dir}/atom",
        f"{config.paths.docs_dir}/reference",
        f"{config.paths.docs_dir}/archive",
    ]
    for name in (config_path.name, *dirs):
        if not is_inside(project_root / name, project_root):
            return 2, outside_project_message(project_root / name)
    problem = map_path_problem(project_root / config.paths.context_map, project_root)
    if problem:
        return 2, problem

    # 2. Check for git repository (handle worktrees)
    git_check = _check_git_repo(project_root)
    if git_check is not None:
        return git_check

    # 3. Detect legacy .ontos/scripts/
    legacy_path = project_root / ".ontos" / "scripts"
    if legacy_path.exists() and not options.json_output:
        print("Warning: Legacy .ontos/scripts/ detected. Consider migrating.", file=sys.stderr)

    # Track created items for cleanup on abort
    created_paths = []

    try:
        # 4. Create default config
        if config_path.exists():
            _back_up(config_path, options)
        else:
            created_paths.append(config_path)
        save_project_config(config, config_path)

        # 5. Create directory structure (full type hierarchy)
        for d in dirs:
            p = project_root / d
            if not p.exists():
                # Track newly created directories for cleanup
                # We track the deepest nonexistent parent to avoid orphaned folders
                created_paths.append(p)
            p.mkdir(parents=True, exist_ok=True)

        # 5.5 Scaffold integration (optional, interactive)
        scaffold_paths = _prompt_scaffold(project_root, config, options)
        if scaffold_paths is not None:
            _run_scaffold(
                project_root,
                scaffold_paths,
                quiet=options.json_output,
            )

        # 6. Generate initial context map
        context_map_path = project_root / config.paths.context_map
        if not context_map_path.exists():
            created_paths.append(context_map_path)
        _generate_initial_context_map(
            project_root,
            config,
            quiet=options.json_output,
        )

        # 7. Install hooks (with collision safety and consent)
        hooks_status = 0
        hooks_dir, custom = find_hooks_folder(project_root)
        if custom and not options.skip_hooks:
            hooks_status = 3
            print(
                f"Warning: Git takes its hooks from {hooks_dir.resolve()} (set by "
                "core.hooksPath or a link), which Ontos leaves alone. To use its "
                "hooks, call 'ontos hook pre-commit' and 'ontos hook pre-push' from "
                "yours.",
                file=sys.stderr,
            )
        elif _confirm_hooks(options, hooks_dir):
            hooks_status = _install_hooks(hooks_dir, options)

    except KeyboardInterrupt:
        # Cleanup partial initialization on Ctrl+C (reverse order)
        for p in reversed(created_paths):
            try:
                if p.is_file():
                    p.unlink()
                elif p.is_dir():
                    # Only remove if empty to avoid accidental data loss
                    if not any(p.iterdir()):
                        p.rmdir()
            except Exception:
                pass
        if not options.json_output:
            print("\nInit aborted. Cleanup complete.")
        return 130, "Aborted by user"  # Standard SIGINT exit code

    # 8. Auto-generate AGENTS.md (non-fatal on failure)
    _generate_agents_file(project_root, quiet=options.json_output)

    # 9. Build success message
    msg = f"Initialized Ontos in {project_root}\n"
    msg += f"Created: .ontos.toml, {config.paths.context_map}\n"
    msg += "Using Claude Code? Run 'ontos export claude' to connect CLAUDE.md too"

    return hooks_status, msg


def init_command(options: InitOptions) -> int:
    """Initialize Ontos project and return exit code only."""
    exit_code, _ = _run_init_command(options)
    return exit_code


def _check_git_repo(project_root: Path) -> Optional[Tuple[int, str]]:
    """Check if path is a valid git repository (handles worktrees)."""
    git_path = project_root / ".git"

    if git_path.is_dir():
        return None  # Normal git repo

    if git_path.is_file():
        # Git worktree or submodule - .git is a file pointing to actual repo
        return None  # Still valid

    return 2, "Not a git repository. Run 'git init' first."


def _generate_initial_context_map(root: Path, config, *, quiet: bool = False) -> None:
    """Generate initial context map by running the map command.

    Non-fatal on failure - creates placeholder if native command fails.
    """
    try:
        from ontos.commands.map import map_command, MapOptions

        # Save current working directory and change to project root
        import os
        original_cwd = os.getcwd()
        try:
            os.chdir(str(root))

            options = MapOptions(
                strict=False,
                json_output=False,
                quiet=True,  # Suppress verbose output during init
            )
            exit_code = map_command(options)

            if exit_code == 0 and not quiet:
                print("   ✓ Context map generated", file=sys.stderr)
            elif exit_code == 1 and not quiet:
                print(
                    "   ⚠ Context map generated, but some documents have errors. "
                    "Run 'ontos map' to see them.",
                    file=sys.stderr,
                )
            elif exit_code != 0 and not quiet:
                print(f"Warning: Context map generation returned code {exit_code}", file=sys.stderr)
        finally:
            os.chdir(original_cwd)

    except Exception as e:
        # Fallback: create a minimal context map placeholder
        if not quiet:
            print(f"Warning: Could not generate context map: {e}", file=sys.stderr)
        try:
            context_map_path = root / config.paths.context_map
            if not context_map_path.exists():
                context_map_path.write_text(
                    "# Ontos Context Map\n\n"
                    "> Run `ontos map` to generate the full context map.\n"
                )
                if not quiet:
                    print("   ✓ Created placeholder context map", file=sys.stderr)
        except Exception as fallback_error:
            if not quiet:
                print(
                    f"Warning: Could not create placeholder: {fallback_error}",
                    file=sys.stderr,
                )


def _generate_agents_file(root: Path, *, quiet: bool = False) -> None:
    """Create AGENTS.md, or add the Ontos block to an existing one.

    A failure here does not fail init.
    """
    try:
        from ontos.core.instruction_artifacts import generate_agents_files

        exit_code, message = generate_agents_files(
            repo_root=root,
            output_path=root / "AGENTS.md",
        )

        if not quiet:
            prefix = "   ✓ " if exit_code == 0 else "Warning: "
            print(prefix + message, file=sys.stderr)
    except Exception as e:
        if not quiet:
            print(f"Warning: Could not generate AGENTS.md: {e}", file=sys.stderr)


def _install_hooks(hooks_dir: Path, options: InitOptions) -> int:
    """Install git hooks with collision safety."""
    try:
        hooks_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"Warning: Could not access hooks directory: {e}", file=sys.stderr)
        return 3

    hooks = ["pre-push", "pre-commit"]
    skipped = []

    for hook in hooks:
        hook_path = hooks_dir / hook
        try:
            is_link = hook_path.is_symlink()
            if hook_path.exists() and hook_path.read_text(
                encoding="utf-8", errors="replace"
            ) == _shim_text(hook):
                if not is_link:
                    _write_shim_hook(hook_path, hook)
            elif is_link or hook_path.exists():
                # The file behind a link is not ours to change.
                if options.force or (_is_ontos_hook(hook_path) and not is_link):
                    if hook_path.exists():
                        _back_up(hook_path, options)
                    hook_path.unlink()
                    _write_shim_hook(hook_path, hook)
                else:
                    skipped.append(hook)
                    print(
                        f"Warning: Existing {hook} hook detected. Skipping. "
                        "Use --force to overwrite, or manually integrate.",
                        file=sys.stderr,
                    )
            else:
                _write_shim_hook(hook_path, hook)
        except PermissionError as e:
            print(
                f"Warning: Cannot write {hook} hook (permission denied): {e}",
                file=sys.stderr,
            )
            skipped.append(hook)
        except Exception as e:
            print(f"Warning: Failed to install {hook} hook: {e}", file=sys.stderr)
            skipped.append(hook)

    return 3 if skipped else 0


def _back_up(path: Path, options: InitOptions) -> None:
    from ontos.core.backup import back_up

    backup = back_up(path)
    if not options.json_output:
        print(f"Saved your previous {path.name} as {backup.name}", file=sys.stderr)


def _is_ontos_hook(path: Path) -> bool:
    """Check if hook file is an Ontos shim (uses explicit marker)."""
    try:
        content = path.read_text()
        return ONTOS_HOOK_MARKER in content
    except Exception:
        return False


def _shim_text(hook_type: str) -> str:
    """
    Return the minimal shim hook with marker.
    
    Per Spec v1.1 Section 4.6: Python-based shim hooks with 3-method fallback:
    1. PATH lookup (preferred)
    2. The ontos package of the Python that runs the hook
    3. Graceful degradation (allow operation, warn)
    """
    return f'''#!/usr/bin/env python3
{ONTOS_HOOK_MARKER}
"""Ontos {hook_type} hook. Delegates to ontos CLI."""
import subprocess
import sys

def run_hook():
    """Try multiple methods to invoke ontos hook."""
    args = ["hook", "{hook_type}"] + sys.argv[1:]

    # Method 1: PATH lookup (preferred)
    try:
        return subprocess.call(["ontos"] + args)
    except FileNotFoundError:
        pass

    # Method 2: the package of this Python. "-m ontos" would look in the project first
    try:
        from ontos.cli import main
    except ImportError:
        pass
    else:
        sys.argv[1:] = args
        return main()

    # Method 3: Graceful degradation
    print("Warning: ontos not found. Skipping hook.", file=sys.stderr)
    return 0

if __name__ == "__main__":
    sys.exit(run_hook())
'''


def _write_shim_hook(path: Path, hook_type: str) -> None:
    import os
    import stat

    path.write_text(_shim_text(hook_type), encoding='utf-8')

    # Set executable permission (no-op on Windows, required on Unix)
    if os.name != 'nt':  # Not Windows
        try:
            current_mode = path.stat().st_mode
            path.chmod(current_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass  # Silently continue if chmod fails
