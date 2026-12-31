{{- define "packages.locked" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: ["ALL"]
{{- end -}}

{{/* What each of Pulp's own processes has in common. */}}
{{- define "packages.pulp" -}}
image: {{ printf "%s/pulp%s" .root.Values.registry .root.Values.images.pulp }}
env:
  - {name: PACKAGES_HOST, value: {{ .root.Values.host | quote }}}
  - {name: PACKAGES_GITHUB, value: {{ .root.Values.github | toJson | quote }}}
{{ include "packages.locked" . }}
volumeMounts:
  - {name: data, mountPath: /data}
  - {name: tmp, mountPath: /tmp, subPath: {{ .name }}}
{{- end -}}
