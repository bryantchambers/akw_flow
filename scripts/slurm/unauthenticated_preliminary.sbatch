#!/usr/bin/env bash
#SBATCH --job-name=qmodel-screen
#SBATCH --partition=compregular
#SBATCH --gres=gpu:a100:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=24G
#SBATCH --time=01:45:00
#SBATCH --output=.runtime/gpu/preliminary-%j.log
set -euo pipefail
cd "${SLURM_SUBMIT_DIR:?}"
run=${1:?Pass the prepared run directory}
scenarios=(low medium high)
scenario=${2:-${scenarios[${SLURM_ARRAY_TASK_ID:-0}]}}
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=8 NUMBA_NUM_THREADS=8 PYTHONUNBUFFERED=1
export NUMBA_CACHE_DIR="$SLURM_SUBMIT_DIR/.runtime/gpu/numba-cache"
prefix=/maps/projects/caeg/people/gfx654/miniforge3/envs/qmodel-gpu-a100
nvidia-smi --query-gpu=name,driver_version --format=csv
"$prefix/bin/python" scripts/run_unauthenticated_preliminary.py execute "$run" --scenario "$scenario"
