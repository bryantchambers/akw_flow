#!/usr/bin/env bash
#SBATCH --job-name=qmodel-pulse
#SBATCH --partition=compregular
#SBATCH --nodelist=dandygpun01fl
#SBATCH --gres=gpu:a100:1
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=16
#SBATCH --mem=32G
#SBATCH --time=02:00:00
#SBATCH --output=.runtime/gpu/pulse-%j.log
set -euo pipefail
cd "${SLURM_SUBMIT_DIR:?}"
run=${1:?Pass the prepared pulse experiment directory}
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS="$SLURM_CPUS_PER_TASK" NUMBA_NUM_THREADS="$SLURM_CPUS_PER_TASK" PYTHONUNBUFFERED=1
prefix=/maps/projects/caeg/people/gfx654/miniforge3/envs/qmodel-gpu-a100
mamba_bin=/maps/projects/caeg/people/gfx654/miniforge3/bin/mamba
logdir="$run/slurm-${SLURM_JOB_ID}"
mkdir -p "$logdir"
hostname > "$logdir/hostname.txt"
nvidia-smi --query-gpu=name,uuid,memory.total,driver_version --format=csv > "$logdir/hardware.csv"
if [[ ! -x "$prefix/bin/python" ]]; then "$mamba_bin" create -y -p "$prefix" -c conda-forge python=3.12 pip; fi
"$prefix/bin/python" -m pip install -r scripts/requirements-gpu-a100.lock.txt > "$logdir/environment.log" 2>&1
"$prefix/bin/python" -m pip freeze > "$logdir/requirements.lock.txt"
srun --ntasks=1 "$prefix/bin/python" -m unittest discover -s tests -p test_pulse_routing.py -v > "$logdir/tests.log" 2>&1
srun --ntasks=1 "$prefix/bin/python" scripts/run_pulse_routing.py --run "$run" > "$logdir/run.log" 2>&1
