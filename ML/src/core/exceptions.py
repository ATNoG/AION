"""Exceptions shared across services."""


class TrainingCancelled(BaseException):
    """Raised from a training callback to stop a job that the user cancelled.

    Derives from BaseException, like asyncio.CancelledError, because model
    architectures (including uploaded ones) ignore any Exception raised by the
    status callback, which would let training continue.
    """
