\name{predict_soil_hydraulics}
\alias{predict_soil_hydraulics}
\alias{fill_soil_hydraulics}
\title{Explicit optional hydraulic estimators}
\usage{
predict_soil_hydraulics(df, method = "rosetta", dul_kpa = 33,
                      condition_on_retention = FALSE)
fill_soil_hydraulics(df, method = "rosetta", policy = "strict")
}
\arguments{
\item{df}{Data frame with USDA sand, silt and clay percentages, optional bdod
(fine-earth g/cm3), soc_pct (carbon percent), depth_mid_cm (required by euptfv2).
Filling also accepts supplied SLLL, SDUL, SSAT and cfvo (fragment volume percent).}
\item{method}{One of rosetta, euptfv2, saxton_rawls.}
\item{dul_kpa}{10 or 33 kPa; Saxton-Rawls supports only 33.}
\item{condition_on_retention}{Explicit Rosetta-only conditioning on theta33 and
optional theta1500, with conditioning_basis="fine_earth". Validation leaves this
FALSE to prevent target leakage.}
\item{policy}{strict or legacy; optional estimators always use strict ordering.}
}
\description{Uses the shared Python bridge and the authors' optional model
backends. Prediction returns fine-earth fractions with provenance and explicit
uncertainty semantics. Filling preserves supplied values and converts missing
properties to whole-soil fractions. Retention conditioning is opt-in.
See SOIL_PTF_VALIDATION.md for installation, limitations and validation.}
\value{A data frame with hydraulic properties and JSON provenance.}
