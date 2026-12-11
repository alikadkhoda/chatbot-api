from app.exceptions.base import AppException


class UnsupportedFileTypeError(AppException):
    status_code = 415
    code = "UNSUPPORTED_FILE_TYPE"
    message = "This file type is not supported."


class FileTooLargeError(AppException):
    status_code = 413
    code = "FILE_TOO_LARGE"
    message = "The uploaded file exceeds the maximum allowed size."


class InvalidUploadedFileError(AppException):
    status_code = 400
    code = "INVALID_UPLOADED_FILE"
    message = (
        "The uploaded file is empty or its content does not match its declared type."
    )
