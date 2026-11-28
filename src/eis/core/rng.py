import numpy as np


def make_rng(seed: int) -> np.random.Generator:
    return np.random.default_rng(seed)


def spawn(parent: np.random.Generator, n: int) -> list[np.random.Generator]:
    """Independent child streams, so adding a random component doesn't shift the others' draws."""
    return parent.spawn(n)
