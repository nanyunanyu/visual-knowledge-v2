"""Application domain exceptions."""


class BusinessError(Exception):
    """HTTP-mappable business error."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class SiteAccessBlocked(BusinessError):
    """A site needs operator action before automated access can continue."""

    def __init__(self, detail: str):
        super().__init__(409, detail)


class PreparationIncomplete(BusinessError):
    """The agent lacks evidence to finish mapping or authoring."""

    def __init__(self, detail: str):
        super().__init__(422, detail)
