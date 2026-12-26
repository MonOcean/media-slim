#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# macOS development convenience: use the workspace-local toolchain if present.
if [ -d "$ROOT/.tools/dotnet" ]; then
  export DOTNET_ROOT="$ROOT/.tools/dotnet"
  export PATH="$ROOT/.tools/dotnet:$PATH"
  export DOTNET_CLI_HOME="${DOTNET_CLI_HOME:-$ROOT/.tools/dotnet-home}"
  export NUGET_PACKAGES="${NUGET_PACKAGES:-$ROOT/.tools/nuget}"
fi

if [ -d "$ROOT/.tools" ]; then
  if [ -z "${MEDIASLIM_FFMPEG:-}" ] && [ -f "$ROOT/.tools/bin/ffmpeg" ]; then
    export MEDIASLIM_FFMPEG="$ROOT/.tools/bin/ffmpeg"
  fi
  if [ -z "${MEDIASLIM_FFPROBE:-}" ] && [ -f "$ROOT/.tools/bin/ffprobe" ]; then
    export MEDIASLIM_FFPROBE="$ROOT/.tools/bin/ffprobe"
  fi
  if [ -z "${MEDIASLIM_EXIFTOOL:-}" ]; then
    for d in "$ROOT"/.tools/exiftool-*; do
      if [ -f "$d/exiftool" ]; then
        export MEDIASLIM_EXIFTOOL="$d/exiftool"
        break
      fi
    done
  fi
  if [ -z "${MEDIASLIM_CWEBP:-}" ]; then
    if command -v cwebp >/dev/null 2>&1; then
      export MEDIASLIM_CWEBP="$(command -v cwebp)"
    fi
  fi
  if [ -z "${MEDIASLIM_PERL:-}" ] && [ -x /usr/bin/perl ]; then
    export MEDIASLIM_PERL=/usr/bin/perl
  fi
fi

export DOTNET_CLI_TELEMETRY_OPTOUT=1
export DOTNET_NOLOGO=1
export DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1

dotnet test tests/MediaSlim.Tests/MediaSlim.Tests.csproj "$@"
