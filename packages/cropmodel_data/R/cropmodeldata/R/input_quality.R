# Shared policy implementation: explicit Python bridge, matching JSON records.
audit_input_quality <- function(path, kind) .data_request("audit_input_quality", list(path=path, kind=kind))
repair_input_quality <- function(path, kind, output_path=NULL, max_gap_days=3L, repair_rain=FALSE,
                                 policy=NULL, in_place=FALSE, dry_run=FALSE)
  .data_request("repair_input_quality", list(path=path, kind=kind, output_path=output_path,
    max_gap_days=as.integer(max_gap_days), repair_rain=repair_rain,
    policy=policy, in_place=in_place, dry_run=dry_run))

repair_input_dataset <- function(manifest, dry_run=TRUE)
  .data_request("repair_input_dataset", list(manifest=manifest, dry_run=dry_run))
