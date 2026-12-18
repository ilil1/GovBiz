{{/* Keep the installed repository when a release pins a new digest. */}}
{{- define "govbiz.image" -}}
  {{- $image := .Values.image -}}
  {{- with get .Values.imageDigests .Values.profile -}}
    {{- $image = printf "%s@%s" (first (splitList "@" $image)) . -}}
  {{- end -}}
  {{- $image -}}
{{- end -}}
