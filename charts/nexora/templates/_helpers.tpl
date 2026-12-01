{{/* The platform image, pinned by digest: a mutable tag is rejected at render time (and by Kyverno at admission). */}}
{{- define "nexora.image" -}}
{{- $digest := required "image.digest is required" .Values.image.digest -}}
{{- if not (regexMatch "^sha256:[a-f0-9]{64}$" $digest) -}}
{{- fail "image.digest must be sha256:<64 hex>" -}}
{{- end -}}
{{- printf "%s@%s" (required "image.repository is required" .Values.image.repository) $digest -}}
{{- end -}}

{{- define "nexora.namespace" -}}
{{- required "namespace.name is required" .Values.namespace.name -}}
{{- end -}}
