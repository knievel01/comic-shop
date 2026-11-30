# Price catalog (ADR-0004 reference data) in Aurora DSQL: serverless Postgres, IAM tokens instead of passwords.
resource "aws_dsql_cluster" "katalog" {
  deletion_protection_enabled = true
  tags = {
    Name = "comics-katalog"
  }
}

data "aws_iam_user" "leser" {
  for_each  = toset(var.leser_user)
  user_name = each.value
}

# DSQL maps database roles to IAM *roles* (not users): the comic helper assumes this role with its own keys, asks
# DSQL for a token as it and connects as database role katalog_leser (scripts/katalog/laden.py --leser).
data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [for u in data.aws_iam_user.leser : u.arn]
    }
  }
}

resource "aws_iam_role" "katalog_leser" {
  name               = "comics-katalog-leser"
  assume_role_policy = data.aws_iam_policy_document.trust.json
}

data "aws_iam_policy_document" "connect" {
  statement {
    sid       = "ConnectAsDatabaseRole"
    actions   = ["dsql:DbConnect"]
    resources = [aws_dsql_cluster.katalog.arn]
  }
}

resource "aws_iam_role_policy" "connect" {
  name   = "comics-katalog-connect"
  role   = aws_iam_role.katalog_leser.id
  policy = data.aws_iam_policy_document.connect.json
}
