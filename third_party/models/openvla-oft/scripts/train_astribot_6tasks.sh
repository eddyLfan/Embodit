#!/usr/bin/env bash
# Serial LoRA (r=32) fine-tune of OpenVLA-OFT on 6 Astribot LeRobot v2.1 tasks.
# Official OFT ALOHA recipe: batch 4/GPU x 8 GPUs, action chunk 50, 15k steps, ckpt every 2k.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PERSIST="/media/vlm/vlm-model/asset_llm_ckpt/vla-representation/project/yifan/persistent_env"
DATA_ROOT="/media/vlm/vlm-model/asset_llm_ckpt/vla-representation/project/yifan/openpi/data/lerobot/astribot"
VLA_PATH="${ROOT}/ckpts/openvla-7b"
RUN_ROOT="${ROOT}/runs/astribot"
NPROC="${NPROC:-8}"
BATCH="${BATCH:-4}"
ACCUM="${ACCUM:-1}"
MAX_STEPS="${MAX_STEPS:-15000}"
DECAY="${DECAY:-10000}"          # LR decays 10x after this step (official recipe decays at ~half of training)
export PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"

# shellcheck disable=SC1091
source "${PERSIST}/init.sh"
conda activate openvla-oft
cd "${ROOT}"

TASKS=(
  pick_block_into_basket_fix
  arrange_blocks_letter_shape
  pick_cup_rack_drawer3
  find_fruit_under_towel
  build_bridge_with_blocks
  stand_stick
)

mkdir -p "${RUN_ROOT}" "${ROOT}/logs"

for TASK in "${TASKS[@]}"; do
  echo "============================================================"
  echo "Starting LoRA FT: ${TASK} (batch ${BATCH} x accum ${ACCUM} x ${NPROC} GPUs)"
  echo "============================================================"
  torchrun --standalone --nnodes 1 --nproc-per-node "${NPROC}" vla-scripts/finetune.py \
    --vla_path "${VLA_PATH}" \
    --data_format lerobot \
    --data_root_dir "${DATA_ROOT}" \
    --dataset_name "${TASK}" \
    --run_root_dir "${RUN_ROOT}" \
    --use_lora True \
    --lora_rank 32 \
    --lora_dropout 0.0 \
    --merge_lora_during_training True \
    --use_l1_regression True \
    --use_diffusion False \
    --use_film False \
    --num_images_in_input 3 \
    --use_proprio True \
    --batch_size "${BATCH}" \
    --grad_accumulation_steps "${ACCUM}" \
    --learning_rate 5e-4 \
    --num_steps_before_decay "${DECAY}" \
    --max_steps "${MAX_STEPS}" \
    --save_freq 2000 \
    --save_latest_checkpoint_only False \
    --image_aug True \
    --use_wandb False \
    --run_id_note "astribot--50_acts_chunk--continuous_acts--L1_regression--3_imgs--proprio" \
    2>&1 | tee "${ROOT}/logs/${TASK}.log"
  echo "Finished ${TASK}"
done

echo "All 6 Astribot LoRA fine-tunes completed."
