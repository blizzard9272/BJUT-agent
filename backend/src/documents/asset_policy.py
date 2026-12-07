"""Separate bounded original storage from much smaller evidence extraction."""
from hashlib import sha256

MAX_ORIGINAL_BYTES = 32 * 1024 * 1024
MAX_PARSE_BYTES = 5 * 1024 * 1024
MAX_MEDIA_IMAGE_BYTES = 5 * 1024 * 1024
MAX_MEDIA_PER_NOTICE = 12
MAX_MEDIA_BYTES_PER_NOTICE = 24 * 1024 * 1024
MAX_MEDIA_BYTES_PER_RUN = 80 * 1024 * 1024
MEDIA_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif'}
IMAGE_FORMAT_EXTENSIONS = {'JPEG': '.jpg', 'PNG': '.png', 'WEBP': '.webp', 'GIF': '.gif'}
IMAGE_MIME_EXTENSIONS = {
    'image/jpeg': '.jpg',
    'image/jpg': '.jpg',
    'image/png': '.png',
    'image/webp': '.webp',
    'image/gif': '.gif',
}
PARSE_LIMIT_REASONS = {
    'asset_pdf_page_limit': 'pdf_page_limit',
    'asset_sheet_limit': 'sheet_limit',
    'asset_text_limit': 'text_limit',
    'asset_image_pixel_limit': 'image_pixel_limit',
}


def original_only_manifest(raw, reason):
    return {'parser_version': 'p33-assets-original-only-1',
            'original_sha256': sha256(raw).hexdigest(), 'status': 'original_only',
            'content_scope': 'unread', 'reason': reason,
            'body': '', 'blocks': [], 'artifacts': [], 'artifact_sha256': {},
            'warnings': ['原件已保存，未解析文件内容；只可引用所属通知正文，不能推断附件内的事实。']}
