"""Joint intent BCE and slot cross-entropy losses with explicit empty-term skipping."""

from __future__ import annotations

import torch
import torch.nn.functional as F

IGNORE_INDEX = -100


def compute_joint_loss(
    intent_logits: torch.Tensor,
    slot_logits: torch.Tensor,
    intent_labels: torch.Tensor,
    intent_loss_mask: torch.Tensor,
    slot_labels: torch.Tensor,
) -> dict[str, torch.Tensor]:
    """Compute L = L_intent + L_slot with masked/ignored supervision.

    intent_loss_mask is True for samples excluded from intent supervision.
    Empty terms contribute a graph-connected zero so backward remains valid.
    """
    intent_logits_f = intent_logits.float()
    slot_logits_f = slot_logits.float()
    targets = intent_labels.to(dtype=torch.float32, device=intent_logits_f.device)
    keep_intent = (~intent_loss_mask.to(dtype=torch.bool, device=intent_logits_f.device))
    keep_intent_weights = keep_intent.unsqueeze(1).expand_as(intent_logits_f).to(
        intent_logits_f.dtype
    )

    bce = F.binary_cross_entropy_with_logits(
        intent_logits_f, targets, reduction="none"
    )
    intent_valid_count = keep_intent_weights.sum()
    intent_loss = (bce * keep_intent_weights).sum() / intent_valid_count.clamp(min=1.0)

    slot_labels = slot_labels.to(device=slot_logits_f.device)
    flat_slot_logits = slot_logits_f.reshape(-1, slot_logits_f.shape[-1])
    flat_slot_labels = slot_labels.reshape(-1)
    valid_tokens = flat_slot_labels != IGNORE_INDEX
    valid_weights = valid_tokens.to(slot_logits_f.dtype)
    ce = F.cross_entropy(
        flat_slot_logits,
        flat_slot_labels,
        ignore_index=IGNORE_INDEX,
        reduction="none",
    )
    slot_valid_count = valid_weights.sum()
    slot_loss = (ce * valid_weights).sum() / slot_valid_count.clamp(min=1.0)

    return {
        "loss": intent_loss + slot_loss,
        "intent_loss": intent_loss,
        "slot_loss": slot_loss,
    }
