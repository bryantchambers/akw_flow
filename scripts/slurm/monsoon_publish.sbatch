#!/usr/bin/env bash
#SBATCH --job-name=qmodel-monsoon-publish
#SBATCH --partition=compregular
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=4
#SBATCH --mem=12G
#SBATCH --time=00:40:00
#SBATCH --output=.runtime/gpu/monsoon-publish-%j.log
set -euo pipefail
cd "${SLURM_SUBMIT_DIR:?}"
suite=${1:?Pass prepared suite directory}
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=4 PYTHONUNBUFFERED=1
/maps/projects/caeg/people/gfx654/miniforge3/envs/qmodel/bin/python scripts/visualize_monsoon_suite.py \
  "$suite" "knowledge/Monsoon rainfall/results/${suite##*/}"
