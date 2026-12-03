"""Dataset integration point for issue #36."""

from wb.runtime.host import RuntimeFailure


def load_and_verify_dataset(root, services, *, smoke):
    """Load and verify the selected dataset before capturing offline service volumes."""
    if not smoke:
        raise RuntimeFailure("dataset preparation integration is pending (#36)")
