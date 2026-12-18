# Mac app releases (SKY-1303). `just desktop-release` uploads the zip and then
# darwin/<arch>/latest.json from Gilad's machine. The backend only reads them:
# the update feed answers with a short-lived signed link to the zip, so the
# bucket stays private. The backend read grant is in iam.tf.

resource "aws_s3_bucket" "desktop_releases" {
  bucket        = "${local.name}-desktop-releases-${local.account_id}"
  force_destroy = var.environment != "production"
}

resource "aws_s3_bucket_public_access_block" "desktop_releases" {
  bucket                  = aws_s3_bucket.desktop_releases.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# SSE-S3 is enough here: the zips are public builds; only the bucket is private.
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "desktop_releases" {
  bucket = aws_s3_bucket.desktop_releases.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "desktop_releases_bucket" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.desktop_releases.arn,
      "${aws_s3_bucket.desktop_releases.arn}/*",
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "desktop_releases" {
  bucket = aws_s3_bucket.desktop_releases.id
  policy = data.aws_iam_policy_document.desktop_releases_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.desktop_releases]
}
