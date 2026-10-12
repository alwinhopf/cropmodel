\name{spatial_fallback_provider}
\alias{spatial_fallback_provider}
\alias{nearest_land_candidates}
\alias{nearest_input_candidates}
\alias{provider_outcomes}
\alias{fallback_policy_key}
\title{Optional bounded land-mask sampling and provider diagnostics}
\description{Wrap a point provider with optional retries at land-mask pixel centres. Complete inputs are validated before publication. Network and authentication failures do not trigger relocation. See the package README for settings and limitations.}
\usage{
spatial_fallback_provider(processor, settings)
provider_outcomes(output_dir)
fallback_policy_key(config)
}
\arguments{
\item{processor}{A soil or weather point provider.}
\item{settings}{An optional sampling settings list, including enabled, land_mask, land_values and max_distance_m.}
\item{output_dir}{Provider output directory containing diagnostic logs.}
\item{config}{Engine configuration list.}
}
\value{A wrapped provider, diagnostic outcomes, or policy directory key, respectively.}
