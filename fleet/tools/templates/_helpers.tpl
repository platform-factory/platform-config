{{- define "tools.container" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: ["ALL"]
{{- end -}}

{{/*
A tool with one pod, one identity and one port. Arguments: root, name, port, config (file name to
content), files (where they go, if not side by side), args, env, ready (path), disk (or empty), resources, callers (NetworkPolicy peers that may connect).
A StatefulSet, because the pod must stop before its successor opens the same disk.
*/}}
{{- define "tools.single" -}}
{{- $labels := dict "app.kubernetes.io/name" .name }}
apiVersion: v1
kind: ServiceAccount
metadata:
  name: {{ .name }}
automountServiceAccountToken: false
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ .name }}
data:
  {{- range $file, $text := .config }}
  {{ $file }}: |
    {{- $text | trim | nindent 4 }}
  {{- end }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ .name }}
spec:
  type: ClusterIP
  selector: {{ $labels | toJson }}
  ports:
    - {name: http, port: {{ .port }}, targetPort: http}
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: {{ .name }}
  labels: {{ $labels | toJson }}
spec:
  replicas: 1
  serviceName: {{ .name }}
  revisionHistoryLimit: 2
  selector:
    matchLabels: {{ $labels | toJson }}
  template:
    metadata:
      labels: {{ $labels | toJson }}
      annotations:
        checksum/config: {{ .config | toJson | sha256sum }}
    spec:
      serviceAccountName: {{ .name }}
      automountServiceAccountToken: false
      enableServiceLinks: false
      # Time to finish writing. The rest is replayed from the disk at the next start.
      terminationGracePeriodSeconds: 120
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        fsGroupChangePolicy: OnRootMismatch
        seccompProfile: {type: RuntimeDefault}
      containers:
        - name: {{ .name }}
          image: {{ get .root.Values.images .name }}
          args: {{ .args | toJson }}
          {{- with .env }}
          env: {{ . | toJson }}
          {{- end }}
          ports:
            - {name: http, containerPort: {{ .port }}}
          readinessProbe:
            httpGet: {path: {{ .ready }}, port: http}
          livenessProbe:
            tcpSocket: {port: http}
            initialDelaySeconds: 60
          resources: {{ .resources | toJson }}
          {{- include "tools.container" . | nindent 10 }}
          volumeMounts:
            - {name: config, mountPath: /config, readOnly: true}
            - {name: data, mountPath: /data}
            - {name: tmp, mountPath: /tmp}
      volumes:
        - name: config
          configMap:
            name: {{ .name }}
            {{- with .files }}
            items: {{ . | toJson }}
            {{- end }}
        - name: tmp
          emptyDir: {}
        {{- if not .disk }}
        - name: data
          emptyDir: {}
        {{- end }}
  {{- if .disk }}
  # Deleting the StatefulSet keeps the disk. Deleting the PersistentVolumeClaim does not.
  volumeClaimTemplates:
    - apiVersion: v1
      kind: PersistentVolumeClaim
      metadata:
        name: data
      spec:
        accessModes: [ReadWriteOnce]
        resources:
          requests: {storage: {{ .disk }}}
  {{- end }}
---
# On top of the namespace's own rules, which refuse everything except names (DNS) and Google's metadata.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{ .name }}
spec:
  podSelector:
    matchLabels: {{ $labels | toJson }}
  policyTypes: [Ingress, Egress]
  {{- with .callers }}
  ingress:
    - from: {{ . | toJson }}
      ports:
        - {protocol: TCP, port: http}
  {{- end }}
  egress: {{ .egress | toJson }}
{{- end -}}

{{/* Grafana reads, the collector and the receiver write. Nothing else may reach the stores, which trust the environment name they are given. */}}
{{- define "tools.callers" -}}
- podSelector:
    matchLabels: {app.kubernetes.io/name: grafana}
- namespaceSelector:
    matchLabels: {kubernetes.io/metadata.name: platform-collector}
  podSelector:
    matchLabels: {app.kubernetes.io/name: collector}
- namespaceSelector:
    matchLabels: {kubernetes.io/metadata.name: platform-receiver}
  podSelector:
    matchLabels: {app.kubernetes.io/name: receiver}
{{- end -}}

{{/* Google's bucket service has no fixed addresses, so this allows HTTPS to any public one. */}}
{{- define "tools.bucketAccess" -}}
- to:
    - ipBlock:
        cidr: 0.0.0.0/0
        except: [10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16]
  ports:
    - {protocol: TCP, port: 443}
{{- end -}}
