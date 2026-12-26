#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ -d "$ROOT/.tools/dotnet" ]; then
  export DOTNET_ROOT="$ROOT/.tools/dotnet"
  export PATH="$ROOT/.tools/dotnet:$PATH"
  export DOTNET_CLI_HOME="${DOTNET_CLI_HOME:-$ROOT/.tools/dotnet-home}"
  export NUGET_PACKAGES="${NUGET_PACKAGES:-$ROOT/.tools/nuget}"
fi

export DOTNET_CLI_TELEMETRY_OPTOUT=1
export DOTNET_NOLOGO=1
export DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1

dotnet build MediaSlim.slnx "$@"
