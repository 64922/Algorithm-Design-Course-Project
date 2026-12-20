import math

import pytest
import torch
import torch.nn.functional as F
from e1.losses import IGNORE_INDEX, compute_joint_loss


def _manual_intent(logits, labels, mask):
    bce = F.binary_cross_entropy_with_logits(logits, labels, reduction="none")
    keep = (~mask).unsqueeze(1).expand_as(bce)
    if keep.any():
        return bce[keep].mean()
    return logits.sum() * 0.0


def test_joint_loss_matches_masked_bce_plus_valid_ce():
    torch.manual_seed(7)
    intent_logits = torch.randn(3, 8, requires_grad=True)
    slot_logits = torch.randn(3, 4, 11, requires_grad=True)
    intent_labels = torch.tensor(
        [[1, 0, 1, 0, 0, 0, 0, 0], [0, 1, 0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 1, 0, 0]],
        dtype=torch.float32,
    )
    # Second sample is masked out of intent supervision.
    intent_mask = torch.tensor([False, True, False])
    slot_labels = torch.tensor(
        [
            [0, 1, 2, 3],
            [0, 4, IGNORE_INDEX, IGNORE_INDEX],
            [IGNORE_INDEX, 5, 6, 7],
        ]
    )

    result = compute_joint_loss(
        intent_logits, slot_logits, intent_labels, intent_mask, slot_labels
    )
    expected_intent = _manual_intent(intent_logits, intent_labels, intent_mask)
    flat_logits = slot_logits.reshape(-1, 11)
    flat_labels = slot_labels.reshape(-1)
    valid = flat_labels != IGNORE_INDEX
    ce = F.cross_entropy(flat_logits, flat_labels, ignore_index=IGNORE_INDEX, reduction="none")
    expected_slot = ce[valid].mean()
    assert torch.allclose(result["intent_loss"], expected_intent)
    assert torch.allclose(result["slot_loss"], expected_slot)
    assert torch.allclose(result["loss"], expected_intent + expected_slot)

    result["loss"].backward()
    assert intent_logits.grad is not None and slot_logits.grad is not None
    # Masked intent sample gets zero gradient.
    assert torch.allclose(
        intent_logits.grad[1], torch.zeros(8), atol=0.0, rtol=0.0
    )
    # Masked/padding slot positions get zero gradient.
    for row, col in ((1, 2), (1, 3), (2, 0)):
        assert torch.allclose(slot_logits.grad[row, col], torch.zeros(11))
    assert not torch.allclose(slot_logits.grad[0, 0], torch.zeros(11))


def test_masked_intent_bce_ignores_masked_rows_and_all_masked_skips_term():
    torch.manual_seed(11)
    intent_logits = torch.tensor(
        [[0.2, -0.1, 0.3, 0.0, 0.0, 0.0, 0.0, 0.0],
         [5.0, -5.0, 2.0, 0.0, 0.0, 0.0, 0.0, 0.0]],
        requires_grad=True,
    )
    labels = torch.tensor(
        [[1, 0, 1, 0, 0, 0, 0, 0], [1, 1, 1, 0, 0, 0, 0, 0]],
        dtype=torch.float32,
    )
    # All intent rows masked, but one valid slot token remains.
    intent_mask = torch.tensor([True, True])
    slot_logits = torch.randn(2, 2, 11, requires_grad=True)
    slot_labels = torch.tensor([[-100, 1], [-100, -100]])
    result = compute_joint_loss(
        intent_logits, slot_logits, labels, intent_mask, slot_labels
    )
    assert result["intent_loss"].item() == 0.0
    assert torch.isfinite(result["slot_loss"])
    assert torch.isfinite(result["loss"])
    # Changing masked intent logits/labels does not alter loss value.
    other = compute_joint_loss(
        intent_logits.detach() + 3.0,
        slot_logits.detach(),
        torch.zeros_like(labels),
        intent_mask,
        slot_labels,
    )
    assert other["loss"].item() == pytest.approx(result["loss"].item(), abs=0.0)
    result["loss"].backward()
    assert torch.allclose(intent_logits.grad, torch.zeros_like(intent_logits))
    assert slot_logits.grad is not None
    assert torch.allclose(slot_logits.grad[0, 0], torch.zeros(11))

    # Masked row values must not leak into the unmasked average.
    one_masked = compute_joint_loss(
        intent_logits.detach(),
        slot_logits.detach(),
        labels,
        torch.tensor([False, True]),
        slot_labels,
    )
    changed_masked = compute_joint_loss(
        intent_logits.detach() * torch.tensor([1.0, 0.0]).unsqueeze(1),
        slot_logits.detach(),
        labels,
        torch.tensor([False, True]),
        slot_labels,
    )
    assert changed_masked["intent_loss"].item() == pytest.approx(
        one_masked["intent_loss"].item(), abs=1e-12
    )


def test_no_valid_slot_tokens_skips_slot_term_with_zero_gradient():
    intent_logits = torch.randn(2, 8, requires_grad=True)
    slot_logits = torch.randn(2, 3, 11, requires_grad=True)
    labels = torch.tensor([[1, 0, 0, 0, 0, 0, 0, 0], [0, 0, 0, 1, 0, 0, 0, 0]], dtype=torch.float32)
    mask = torch.tensor([False, False])
    slot_labels = torch.full((2, 3), IGNORE_INDEX)

    result = compute_joint_loss(intent_logits, slot_logits, labels, mask, slot_labels)
    assert result["slot_loss"].item() == 0.0
    assert result["loss"].item() == pytest.approx(result["intent_loss"].item())
    result["loss"].backward()
    assert torch.allclose(slot_logits.grad, torch.zeros_like(slot_logits))
    assert intent_logits.grad is not None
    assert not torch.allclose(intent_logits.grad, torch.zeros_like(intent_logits))


def test_all_terms_skipped_loss_is_zero_with_finite_zero_gradients():
    intent_logits = torch.randn(2, 8, requires_grad=True)
    slot_logits = torch.randn(2, 3, 11, requires_grad=True)
    labels = torch.zeros(2, 8)
    mask = torch.tensor([True, True])
    slot_labels = torch.full((2, 3), IGNORE_INDEX)

    result = compute_joint_loss(intent_logits, slot_logits, labels, mask, slot_labels)
    assert result["loss"].item() == 0.0
    assert result["intent_loss"].item() == 0.0
    assert result["slot_loss"].item() == 0.0
    assert result["loss"].requires_grad
    result["loss"].backward()
    assert torch.isfinite(intent_logits.grad).all()
    assert torch.isfinite(slot_logits.grad).all()
    assert torch.allclose(intent_logits.grad, torch.zeros_like(intent_logits))
    assert torch.allclose(slot_logits.grad, torch.zeros_like(slot_logits))


def test_all_o_slot_sequence_is_valid_supervision_not_skipped():
    intent_logits = torch.zeros(1, 8, requires_grad=True)
    slot_logits = torch.zeros(1, 4, 11, requires_grad=True)
    labels = torch.tensor([[0, 0, 0, 0, 0, 0, 0, 0]], dtype=torch.float32)
    mask = torch.tensor([False])
    slot_labels = torch.zeros(1, 4, dtype=torch.long)  # all O, including no ignore.
    result = compute_joint_loss(intent_logits, slot_logits, labels, mask, slot_labels)
    expected_slot = math.log(11.0)
    assert result["slot_loss"].item() == pytest.approx(expected_slot, rel=1e-6)
    assert result["slot_loss"].item() > 0.0
    result["loss"].backward()
    assert slot_logits.grad is not None
    assert not torch.allclose(slot_logits.grad, torch.zeros_like(slot_logits))


def test_padding_and_special_ignored_positions_do_not_affect_loss_or_gradients():
    torch.manual_seed(3)
    base_intent = torch.randn(1, 8)
    base_slot = torch.randn(1, 3, 11)
    labels = torch.tensor([[1, 0, 0, 0, 0, 0, 0, 0]], dtype=torch.float32)
    mask = torch.tensor([False])
    slot_labels = torch.tensor([[0, 2, -100]])

    logits_a = base_slot.clone().requires_grad_(True)
    result_a = compute_joint_loss(base_intent, logits_a, labels, mask, slot_labels)

    altered = base_slot.clone()
    altered[0, 2] = torch.tensor([50.0, -50.0, 10.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    logits_b = altered.requires_grad_(True)
    result_b = compute_joint_loss(base_intent, logits_b, labels, mask, slot_labels)
    assert result_b["slot_loss"].item() == pytest.approx(result_a["slot_loss"].item(), abs=1e-7)
    assert result_b["loss"].item() == pytest.approx(result_a["loss"].item(), abs=1e-7)
    result_b["loss"].backward()
    assert torch.allclose(logits_b.grad[0, 2], torch.zeros(11))
