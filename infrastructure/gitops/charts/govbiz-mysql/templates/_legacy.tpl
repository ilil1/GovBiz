{{/* Existing Argo CD Applications can still supply full inline specs during migration. */}}
{{- define "govbiz.legacyResource" -}}
{{- $values := .root.Values -}}
{{- $name := $values.profile -}}
{{- $item := required "Resource does not match the selected profile" (get (get $values.resources .kind) $name) -}}
{{- $spec := deepCopy (required "Missing resource spec" $item.spec) -}}
{{- if eq .kind "StatefulSet" -}}
  {{- if or $spec.volumeClaimTemplates (not (has (toString $spec.replicas) (list "0" "1"))) -}}
    {{- fail "Expected an existing volume and zero or one replica" -}}
  {{- end -}}
  {{- $retention := default dict $spec.persistentVolumeClaimRetentionPolicy -}}
  {{- range $key := list "whenDeleted" "whenScaled" -}}
    {{- if ne (default "Retain" (get $retention $key)) "Retain" }}{{ fail "Unsafe retention" }}{{ end -}}
  {{- end -}}
  {{- $claims := list -}}
  {{- range $volume := $spec.template.spec.volumes -}}
    {{- if hasKey $volume "persistentVolumeClaim" -}}
      {{- $claims = append $claims $volume.persistentVolumeClaim.claimName -}}
    {{- end -}}
  {{- end -}}
  {{- $claim := required "Missing existing PVC" (get $values.existingClaims $name) -}}
  {{- if not (deepEqual $claims (list $claim)) }}{{ fail "Missing, extra or changed PVC" }}{{ end -}}
  {{- with get $values.imageDigests $name -}}
    {{- if ne (len $spec.template.spec.containers) 1 }}{{ fail "Expected one container" }}{{ end -}}
    {{- $container := first $spec.template.spec.containers -}}
    {{- if not (regexMatch "^[^@ ]+@sha256:[0-9a-f]{64}$" $container.image) }}{{ fail "Unpinned image" }}{{ end -}}
    {{- $_ := set $container "image" (printf "%s@%s" (first (splitList "@" $container.image)) .) -}}
  {{- end -}}
{{- end -}}
{{- with $item.labels }}
  labels: {{- toYaml . | nindent 4 }}
{{- end }}
{{- with $item.annotations }}
  annotations: {{- toYaml . | nindent 4 }}
{{- end }}
spec: {{- toYaml $spec | nindent 2 }}
{{- end }}
