import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from repopilot.patches.proposal import (
    MAX_EVIDENCE_CHARS,
    ProposalValidationError,
    _validate_path,
    validate_diff,
)

MAX_SOURCE_FILES = 50
GIT_APPLY_TIMEOUT = 10


@dataclass(frozen=True)
class ApplicabilityResult:
    """Result of checking whether a proposed patch can be applied."""

    applicable: bool
    message: str


def check_patch_applicability(
    diff: str,
    source_files: dict[str, str],
) -> ApplicabilityResult:
    """
    Check patch applicability in an isolated temporary directory.

    Reconstructs supplied source files in a temporary directory
    and runs git apply --check without modifying the actual repository.
    """

    if not isinstance(source_files, dict) or not source_files:
        raise ProposalValidationError(
            "At least one source file is required."
        )

    if len(source_files) > MAX_SOURCE_FILES:
        raise ProposalValidationError(
            "Too many source files supplied."
        )

    # Validate diff structure and approved file boundaries.
    changed_files = validate_diff(diff, set(source_files))

    safe_sources: dict[str, str] = {}
    total_size = 0

    for path, content in source_files.items():
        safe_path = _validate_path(path)

        if not isinstance(content, str):
            raise ProposalValidationError(
                f"Source content for {safe_path} must be text."
            )

        total_size += len(content)

        if total_size > MAX_EVIDENCE_CHARS:
            raise ProposalValidationError(
                "Combined source evidence exceeds the size limit."
            )

        safe_sources[safe_path] = content

    if not set(changed_files).issubset(safe_sources):
        raise ProposalValidationError(
            "Patch references files not supplied as source evidence."
        )

    with tempfile.TemporaryDirectory(
        prefix="repopilot_patch_check_"
    ) as temporary_directory:

        root = Path(temporary_directory).resolve()

        # Reconstruct source files in the isolated directory.
        for relative_path, content in safe_sources.items():
            target = root.joinpath(
                *PurePosixPath(relative_path).parts
            )

            target.parent.mkdir(parents=True, exist_ok=True)

            # Ensure the resolved target remains inside the temp directory.
            resolved_target = target.resolve()

            try:
                resolved_target.relative_to(root)
            except ValueError as exc:
                raise ProposalValidationError(
                    "Source path escapes the temporary directory."
                ) from exc

            # Write raw UTF-8 bytes to preserve line endings on Windows.
            resolved_target.write_bytes(content.encode("utf-8"))

        try:
            # Initialize an isolated Git repository.
            init_result = subprocess.run(
                ["git", "init", "--quiet"],
                cwd=root,
                capture_output=True,
                timeout=GIT_APPLY_TIMEOUT,
                check=False,
            )

            if init_result.returncode != 0:
                return ApplicabilityResult(
                    applicable=False,
                    message=(
                        init_result.stderr.decode(
                            "utf-8", errors="replace"
                        ).strip()
                        or "Could not initialize temporary Git repository."
                    ),
                )

            # Check applicability without applying the patch.
            result = subprocess.run(
                [
                    "git",
                    "apply",
                    "--check",
                    "--whitespace=nowarn",
                    "--ignore-space-change",
                    "-",
                ],
                cwd=root,
                input=diff.encode("utf-8"),
                capture_output=True,
                timeout=GIT_APPLY_TIMEOUT,
                check=False,
            )

        except FileNotFoundError:
            return ApplicabilityResult(
                applicable=False,
                message="Git executable was not found.",
            )

        except subprocess.TimeoutExpired:
            return ApplicabilityResult(
                applicable=False,
                message="Git applicability check timed out.",
            )

        if result.returncode != 0:
            return ApplicabilityResult(
                applicable=False,
                message=(
                    result.stderr.decode(
                        "utf-8", errors="replace"
                    ).strip()
                    or "Git could not apply the proposed patch."
                ),
            )

        return ApplicabilityResult(
            applicable=True,
            message="Patch is applicable to the supplied source files.",
        )
