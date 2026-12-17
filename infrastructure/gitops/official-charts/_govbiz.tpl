{{/* These templates run only in the Git release. Never evaluate exported cluster values as templates. */}}
{{- define "govbiz.preserve" -}}
{{- $root := index . 0 -}}
{{- $obj := index . 1 -}}
{{- $key := index . 2 -}}
{{- if or (hasKey $obj "Error") (ne $key (printf "%s/%s" $obj.kind $obj.metadata.name)) -}}
  {{- fail "The upstream resource identity changed" -}}
{{- end -}}
{{- $changes := $root.Values.govbiz.patches -}}
{{- if not (hasKey $changes $key) }}{{ fail "Missing installation patch" }}{{ end -}}
{{- range $edit := get $changes $key -}}
  {{- $parent := $obj -}}
  {{- range $part := initial $edit.path -}}
    {{- if kindIs "slice" $parent -}}
      {{- $parent = index $parent (int $part) -}}
    {{- else -}}
      {{- $parent = index $parent $part -}}
    {{- end -}}
  {{- end -}}
  {{- $field := last $edit.path -}}
  {{- if hasKey $edit "value" -}}
    {{- $_ := set $parent $field $edit.value -}}
  {{- else -}}
    {{- $_ := unset $parent $field -}}
  {{- end -}}
{{- end -}}
{{- include "govbiz.checked" (list $root $obj) -}}
{{- end -}}

{{- define "govbiz.checked" -}}
{{- $root := index . 0 -}}
{{- $obj := index . 1 -}}
{{- $layout := $root.Files.Get "govbiz-layout.json" | fromJson -}}
{{- $name := $obj.metadata.name -}}
{{- if or (ne $layout.profile $root.Values.govbiz.profile) (ne $root.Release.Namespace $layout.namespace) (ne $obj.metadata.namespace $layout.namespace) (not (has $name (get $layout.resources $obj.kind | default list))) -}}
  {{- fail "Unexpected object in the installed profile" -}}
{{- end -}}
{{- if has $obj.kind (list "Deployment" "StatefulSet") -}}
  {{- $pod := $obj.spec.template.spec -}}
  {{- if or $obj.spec.volumeClaimTemplates (not (has (toString $obj.spec.replicas) (list "0" "1"))) (ne (len $pod.containers) 1) -}}
    {{- fail "Only a single writer on existing storage is allowed" -}}
  {{- end -}}
  {{- range $policy := $obj.spec.persistentVolumeClaimRetentionPolicy -}}
    {{- if ne $policy "Retain" }}{{ fail "Unsafe volume retention policy" }}{{ end -}}
  {{- end -}}
  {{- $claims := list -}}
  {{- range $volume := $pod.volumes -}}
    {{- if $volume.hostPath }}{{ fail "Host-bound storage is not supported" }}{{ end -}}
    {{- if $volume.persistentVolumeClaim -}}
      {{- $mounted := false -}}
      {{- range $mount := (first $pod.containers).volumeMounts -}}
        {{- if eq $mount.name $volume.name }}{{ $mounted = true }}{{ end -}}
      {{- end -}}
      {{- if not $mounted }}{{ fail "Installed volume is not mounted" }}{{ end -}}
      {{- $claims = append $claims $volume.persistentVolumeClaim.claimName -}}
    {{- end -}}
  {{- end -}}
  {{- if or (eq $obj.kind "StatefulSet") (eq $name "prefect") -}}
    {{- $claim := required "Missing installed PVC" (get $root.Values.govbiz.existingClaims $name) -}}
    {{- if not (deepEqual $claims (list $claim)) }}{{ fail "Installed PVC changed" }}{{ end -}}
  {{- else if $claims -}}
    {{- fail "Unexpected new data volume" -}}
  {{- end -}}
  {{- $container := first $pod.containers -}}
  {{- if not (regexMatch "^[^@ ]+@sha256:[0-9a-f]{64}$" $container.image) }}{{ fail "Unpinned application image" }}{{ end -}}
  {{- $digest := get (default dict $layout.imageDigests) $name -}}
  {{- if $digest -}}
    {{- if not (regexMatch "^sha256:[0-9a-f]{64}$" $digest) }}{{ fail "Invalid image digest" }}{{ end -}}
    {{- $previous := $container.image -}}
    {{- $_ := set $container "image" (printf "%s@%s" (first (splitList "@" $previous)) $digest) -}}
    {{- range $init := $pod.initContainers -}}
      {{- if eq $init.image $previous }}{{ $_ := set $init "image" $container.image }}{{ end -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- toYaml $obj -}}
{{- end -}}

{{- define "govbiz.retained" -}}
{{- $layout := .Files.Get "govbiz-layout.json" | fromJson -}}
{{- $expected := list -}}
{{- $writers := list -}}
{{- range $kind, $names := $layout.resources -}}
  {{- range $name := $names -}}
    {{- $expected = append $expected (printf "%s/%s" $kind $name) -}}
    {{- if or (eq $kind "StatefulSet") (and (eq $kind "Deployment") (eq $name "prefect")) -}}
      {{- $writers = append $writers $name -}}
    {{- end -}}
  {{- end -}}
{{- end -}}
{{- $actual := keys .Values.govbiz.patches -}}
{{- range $obj := .Values.govbiz.retained -}}
  {{- $actual = append $actual (printf "%s/%s" $obj.kind $obj.metadata.name) -}}
{{- end -}}
{{- if not (deepEqual (sortAlpha $expected) (sortAlpha $actual)) }}{{ fail "Incomplete installation" }}{{ end -}}
{{- $claims := .Values.govbiz.existingClaims -}}
{{- if or (not (deepEqual (sortAlpha $writers) (sortAlpha (keys $claims)))) (ne (len $claims) (len (uniq (values $claims)))) -}}
  {{- fail "Missing, reused or unreferenced PVC" -}}
{{- end -}}
{{- range $obj := .Values.govbiz.retained }}
---
{{ include "govbiz.checked" (list $ $obj) }}
{{ end -}}
{{- end -}}
