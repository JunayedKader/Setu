{{/*
Reusable snippets for the templates. A file starting with "_" renders nothing by itself; templates pull these in
with `include "name" .` (the dot passes the current values along).
*/}}

{{/*
Standard labels on every object (https://kubernetes.io/docs/concepts/overview/working-with-objects/common-labels/).
They let you select everything of one release: `kubectl get all -l app.kubernetes.io/instance=setu-data`.
Usage: include "setu-data.labels" (dict "root" $ "component" "redis")
*/}}
{{- define "setu-data.labels" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/part-of: setu
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end }}

{{/*
Selector labels: the subset a Service and a StatefulSet use to find their pods. Must never change after install
(a StatefulSet's selector is immutable), so it holds no version.
*/}}
{{- define "setu-data.selector" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end }}

{{/*
Container hardening, the same rules as the app's pods (Phase 12): no root, no privilege escalation, no Linux
capabilities, read-only root filesystem (only mounted volumes are writable), the runtime's default seccomp filter
(blocks rarely-needed, risky system calls). This is what Pod Security "restricted" asks for (enforced in Phase 17).
*/}}
{{- define "setu-data.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end }}
