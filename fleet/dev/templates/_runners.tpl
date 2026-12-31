{{/* GitHub has no fixed addresses, so this allows HTTPS to any public one, and to no private one. */}}
{{- define "runners.toInternet" -}}
- to:
    - ipBlock:
        cidr: 0.0.0.0/0
        except: [10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16]
  ports:
    - {protocol: TCP, port: 443}
{{- end -}}

{{/* One container, from one publisher's image, pinned by its digest. */}}
{{- define "runners.onlyImage" -}}
variables.pod.containers.size() == 1 &&
(!has(variables.pod.initContainers) || variables.pod.initContainers.size() == 0) &&
(!has(variables.pod.ephemeralContainers) || variables.pod.ephemeralContainers.size() == 0) &&
variables.pod.containers[0].image.startsWith("{{ . }}") &&
variables.pod.containers[0].image.matches("^[^@]+@sha256:[0-9a-f]{64}$")
{{- end -}}
