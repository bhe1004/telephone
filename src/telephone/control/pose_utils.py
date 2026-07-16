"""Small pose operations matching the public base-frame action contract."""

from __future__ import annotations

import numpy as np


def skew(vector: np.ndarray) -> np.ndarray:
    x, y, z = np.asarray(vector, dtype=np.float64)
    return np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]], dtype=np.float64)


def rotation_vector_to_matrix(rotation_vector: np.ndarray) -> np.ndarray:
    """Convert an axis-angle rotation vector to a 3x3 rotation matrix."""
    vector = np.asarray(rotation_vector, dtype=np.float64)
    if vector.shape != (3,):
        raise ValueError(f"Rotation vector must have shape (3,), got {vector.shape}.")
    angle = float(np.linalg.norm(vector))
    if angle < 1e-12:
        cross = skew(vector)
        return np.eye(3) + cross + 0.5 * cross @ cross
    axis = vector / angle
    cross = skew(axis)
    return np.eye(3) + np.sin(angle) * cross + (1.0 - np.cos(angle)) * (cross @ cross)


def rotation_matrix_to_vector(rotation_matrix: np.ndarray) -> np.ndarray:
    """Convert a 3x3 rotation matrix to its shortest axis-angle vector."""
    rotation = np.asarray(rotation_matrix, dtype=np.float64)
    if rotation.shape != (3, 3):
        raise ValueError(f"Rotation matrix must have shape (3, 3), got {rotation.shape}.")
    cosine = float(np.clip((np.trace(rotation) - 1.0) * 0.5, -1.0, 1.0))
    angle = float(np.arccos(cosine))
    antisymmetric = np.array(
        [
            rotation[2, 1] - rotation[1, 2],
            rotation[0, 2] - rotation[2, 0],
            rotation[1, 0] - rotation[0, 1],
        ],
        dtype=np.float64,
    )
    if angle < 1e-8:
        return 0.5 * antisymmetric
    sine = float(np.sin(angle))
    if abs(sine) < 1e-7:
        eigenvalues, eigenvectors = np.linalg.eig(rotation)
        axis = np.real(eigenvectors[:, np.argmin(np.abs(eigenvalues - 1.0))])
        axis /= np.linalg.norm(axis)
        return angle * axis
    return angle * antisymmetric / (2.0 * sine)


def compose_corrective_pose(
    current_position: np.ndarray,
    current_rotation: np.ndarray,
    translation_error_base: np.ndarray,
    rotation_error_base: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Apply base-frame errors to a current end-effector pose."""
    target_position = np.asarray(current_position, dtype=np.float64) + np.asarray(
        translation_error_base, dtype=np.float64
    )
    target_rotation = rotation_vector_to_matrix(rotation_error_base) @ np.asarray(
        current_rotation, dtype=np.float64
    )
    return target_position, target_rotation
