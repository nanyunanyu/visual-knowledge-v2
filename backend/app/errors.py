"""Application domain exceptions."""


class BusinessError(Exception):
    """HTTP-mappable business error."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
