from fastapi import HTTPException, status


class ResourceAlreadyExistException(HTTPException):
    status_code = status.HTTP_409_CONFLICT

    def __init__(self, resource: str, name: str):
        super().__init__(
            status_code=self.status_code,
            detail=f"{resource} [{name}] already exists",
        )


class ResourceNotFoundException(HTTPException):
    status_code = status.HTTP_404_NOT_FOUND

    def __init__(self, resource: str, name: str = ""):
        super().__init__(
            status_code=self.status_code,
            detail=f"{resource} {f'[{name}] ' if name else ''}Not Found",
        )
