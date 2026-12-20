# Chart sandbox domain (SKY-1337). Model-written chart code runs on its own
# registrable domain, one subdomain per conversation, so it never shares an
# origin, cookies or storage with the app:
#   production  https://<hash>.skynetusercontent.com/
#   staging     https://<hash>.staging.skynetusercontent.com/
# Every subdomain serves the same static host page (usercontent/index.html and
# host.mjs). The response headers come from usercontent/headers.json, the same
# file that the local server (usercontent/serve.mjs) reads.
#
# This stack uses the public hosted zone that already exists for the domain.
# It never creates a zone. Apply it only after the registrar points the
# domain at that zone's name servers, or the certificate stays unvalidated.
#
#   terraform init -backend-config="bucket=<bootstrap output state_bucket>"
#   terraform plan -out=usercontent.tfplan
#
# A change to the host page changes the S3 objects. CloudFront keeps the old
# copy for up to a day; after an apply, run
#   aws cloudfront create-invalidation --distribution-id <id> --paths '/*'
# for each distribution in the output.

terraform {
  required_version = ">= 1.11.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.70"
    }
  }

  # Partial configuration: pass the bucket at init time.
  backend "s3" {
    key          = "usercontent/terraform.tfstate"
    region       = "us-east-2"
    encrypt      = true
    use_lockfile = true
  }
}

locals {
  tags = {
    Project   = "skynet"
    ManagedBy = "terraform"
    Stack     = "usercontent"
  }
}

provider "aws" {
  region = "us-east-2"

  default_tags {
    tags = local.tags
  }
}

# CloudFront reads its certificate only from us-east-1. The certificate is the
# only resource in that Region.
provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"

  default_tags {
    tags = local.tags
  }
}

variable "zone_id" {
  description = "The existing public Route 53 hosted zone of skynetusercontent.com."
  type        = string
  default     = "Z02062011CFD3KY8F274T"
}

data "aws_caller_identity" "current" {}

data "aws_route53_zone" "usercontent" {
  zone_id = var.zone_id

  lifecycle {
    postcondition {
      condition     = self.name == "skynetusercontent.com" && !self.private_zone
      error_message = "zone_id must be the public hosted zone of skynetusercontent.com."
    }
  }
}

locals {
  config = jsondecode(file("${path.module}/../../../usercontent/headers.json"))

  # Each environment gets its own wildcard, its own frame-ancestors and its
  # own copy of the files (a bucket prefix).
  sites = {
    production = "skynetusercontent.com"
    staging    = "staging.skynetusercontent.com"
  }

  files = {
    "index.html" = "text/html; charset=utf-8"
    "host.mjs"   = "text/javascript; charset=utf-8"
  }

  objects = {
    for pair in setproduct(keys(local.sites), keys(local.files)) :
    "${pair[0]}/${pair[1]}" => { site = pair[0], file = pair[1] }
  }

  # CloudFront sets these two in the security headers block; it refuses them
  # as custom headers.
  security_headers = ["Referrer-Policy", "X-Content-Type-Options"]
}

# ------------------------------------------------------------- certificate

resource "aws_acm_certificate" "usercontent" {
  #checkov:skip=CKV2_AWS_71:one subdomain per conversation needs a wildcard
  provider                  = aws.us_east_1
  domain_name               = "*.${local.sites.production}"
  subject_alternative_names = ["*.${local.sites.staging}"]
  validation_method         = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "validation" {
  for_each = {
    for o in aws_acm_certificate.usercontent.domain_validation_options : o.domain_name => o
  }

  zone_id         = data.aws_route53_zone.usercontent.zone_id
  name            = each.value.resource_record_name
  type            = each.value.resource_record_type
  records         = [each.value.resource_record_value]
  ttl             = 300
  allow_overwrite = true
}

resource "aws_acm_certificate_validation" "usercontent" {
  provider                = aws.us_east_1
  certificate_arn         = aws_acm_certificate.usercontent.arn
  validation_record_fqdns = [for r in aws_route53_record.validation : r.fqdn]
}

# ------------------------------------------------------------------ bucket

resource "aws_s3_bucket" "usercontent" {
  #checkov:skip=CKV2_AWS_61:Terraform writes two fixed files; nothing expires
  bucket        = "skynet-usercontent-${data.aws_caller_identity.current.account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "usercontent" {
  bucket                  = aws_s3_bucket.usercontent.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "usercontent" {
  bucket = aws_s3_bucket.usercontent.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

# SSE-S3 is enough: the files are public source code; only the bucket is private.
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "usercontent" {
  bucket = aws_s3_bucket.usercontent.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_object" "host" {
  for_each = local.objects

  bucket       = aws_s3_bucket.usercontent.id
  key          = each.key
  source       = "${path.module}/../../../usercontent/${each.value.file}"
  etag         = filemd5("${path.module}/../../../usercontent/${each.value.file}")
  content_type = local.files[each.value.file]
}

data "aws_iam_policy_document" "usercontent_bucket" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.usercontent.arn,
      "${aws_s3_bucket.usercontent.arn}/*",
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

  # Each distribution reads only its own environment's prefix.
  dynamic "statement" {
    for_each = local.sites

    content {
      sid       = "CloudFrontRead${title(statement.key)}"
      effect    = "Allow"
      actions   = ["s3:GetObject"]
      resources = ["${aws_s3_bucket.usercontent.arn}/${statement.key}/*"]

      principals {
        type        = "Service"
        identifiers = ["cloudfront.amazonaws.com"]
      }

      condition {
        test     = "StringEquals"
        variable = "AWS:SourceArn"
        values   = [aws_cloudfront_distribution.usercontent[statement.key].arn]
      }
    }
  }
}

resource "aws_s3_bucket_policy" "usercontent" {
  bucket = aws_s3_bucket.usercontent.id
  policy = data.aws_iam_policy_document.usercontent_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.usercontent]
}

# -------------------------------------------------------------- CloudFront

resource "aws_cloudfront_origin_access_control" "usercontent" {
  name                              = "skynet-usercontent"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_response_headers_policy" "usercontent" {
  for_each = local.sites

  #checkov:skip=CKV_AWS_259:HSTS is on; preload does not apply to subdomain hosts
  name = "skynet-usercontent-${each.key}"

  security_headers_config {
    content_security_policy {
      content_security_policy = "frame-ancestors ${join(" ", local.config.frameAncestors[each.key])}; ${local.config.contentSecurityPolicy}"
      override                = true
    }

    referrer_policy {
      referrer_policy = local.config.headers["Referrer-Policy"]
      override        = true
    }

    content_type_options {
      override = true
    }

    strict_transport_security {
      access_control_max_age_sec = 31536000
      include_subdomains         = true
      override                   = true
    }
  }

  custom_headers_config {
    dynamic "items" {
      for_each = {
        for name, value in local.config.headers : name => value if !contains(local.security_headers, name)
      }

      content {
        header   = items.key
        value    = items.value
        override = true
      }
    }
  }
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

# The host page is two small static files on a domain with no cookies, so
# there is no WAF, no logging and no geo restriction.
resource "aws_cloudfront_distribution" "usercontent" {
  #checkov:skip=CKV_AWS_68:static host page, no WAF
  #checkov:skip=CKV2_AWS_47:static host page, no WAF
  #checkov:skip=CKV_AWS_86:static host page, no access logs
  #checkov:skip=CKV_AWS_374:no geo restriction
  #checkov:skip=CKV_AWS_310:one S3 origin, no failover
  for_each = local.sites

  enabled             = true
  comment             = "Skynet chart sandbox (${each.key})"
  aliases             = ["*.${each.value}"]
  default_root_object = "index.html"
  http_version        = "http2and3"
  is_ipv6_enabled     = true
  price_class         = "PriceClass_100"

  origin {
    origin_id                = "host-page"
    domain_name              = aws_s3_bucket.usercontent.bucket_regional_domain_name
    origin_path              = "/${each.key}"
    origin_access_control_id = aws_cloudfront_origin_access_control.usercontent.id
  }

  default_cache_behavior {
    target_origin_id           = "host-page"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    viewer_protocol_policy     = "https-only"
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.usercontent[each.key].id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    acm_certificate_arn      = aws_acm_certificate_validation.usercontent.certificate_arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
}

# --------------------------------------------------------------------- DNS

resource "aws_route53_record" "usercontent" {
  for_each = {
    for pair in setproduct(keys(local.sites), ["A", "AAAA"]) :
    "${pair[0]}-${pair[1]}" => { site = pair[0], type = pair[1] }
  }

  zone_id = data.aws_route53_zone.usercontent.zone_id
  name    = "*.${local.sites[each.value.site]}"
  type    = each.value.type

  alias {
    name                   = aws_cloudfront_distribution.usercontent[each.value.site].domain_name
    zone_id                = aws_cloudfront_distribution.usercontent[each.value.site].hosted_zone_id
    evaluate_target_health = false
  }
}

output "distribution_ids" {
  description = "CloudFront distribution id per environment (for cache invalidation)."
  value       = { for k, d in aws_cloudfront_distribution.usercontent : k => d.id }
}

output "base_urls" {
  description = "NEXT_PUBLIC_USERCONTENT_BASE per environment."
  value       = { for k, domain in local.sites : k => "https://${domain}" }
}
