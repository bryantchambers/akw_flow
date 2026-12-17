#!/usr/bin/env bash
#SBATCH --job-name=qmodel-monsoon
#SBATCH --partition=compregular
#SBATCH --gres=gpu:a100:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --mem=24G
#SBATCH --time=03:30:00
#SBATCH --output=.runtime/gpu/monsoon-%A_%a.log
set -euo pipefail
cd "${SLURM_SUBMIT_DIR:?}"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=8 NUMBA_NUM_THREADS=8 PYTHONUNBUFFERED=1
export NUMBA_CACHE_DIR="$SLURM_SUBMIT_DIR/.runtime/gpu/numba-cache"
nvidia-smi --query-gpu=name,driver_version --format=csv
/maps/projects/caeg/people/gfx654/miniforge3/envs/qmodel-gpu-a100/bin/python scripts/run_monsoon_suite.py execute "${1:?Pass prepared suite directory}" --case "${2:-${SLURM_ARRAY_TASK_ID:-0}}"
