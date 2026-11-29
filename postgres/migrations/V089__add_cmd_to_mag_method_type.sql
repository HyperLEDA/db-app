BEGIN;

ALTER TYPE photometry.mag_method_type ADD VALUE IF NOT EXISTS 'cmd' ;

COMMENT ON TYPE photometry.mag_method_type IS '{
  "psf" : "Point Spread Function photometry for the point source",
  "visual" : "Visual estimate",
  "moments" : "Second-order moments of the spatial spread of a source profile",
  "aperture" : "Aperture photometry",
  "isophotal" : "Magnitude measurement inside a specified isophote",
  "asymptotic" : "Asymptotic (extrapolated) magnitude when the aperture size -> Inf",
  "model" : "Best-fit model of the light distribution",
  "petrosian" : "Petrosian adaptively scaled aperture",
  "kron" : "Kron adaptively scaled aperture",
  "cmd": "Total magnitude estimated from the colour–magnitude diagram (CMD) and the luminosity function of the resolved stellar population"
}' ;

COMMIT;