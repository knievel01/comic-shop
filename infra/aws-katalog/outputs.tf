output "endpoint" {
  value = "${aws_dsql_cluster.katalog.identifier}.dsql.${var.region}.on.aws"
}

output "role_arn" {
  description = "KATALOG_ROLE_ARN of the comic helper; also the ARN for laden.py --leser"
  value       = aws_iam_role.katalog_leser.arn
}

output "katalog_dsn" {
  description = "KATALOG_DSN of the comic helper (no secret in it: the password is an IAM token)"
  value       = "host=${aws_dsql_cluster.katalog.identifier}.dsql.${var.region}.on.aws port=5432 dbname=postgres user=katalog_leser"
}
