{{/*
Reusable snippets (a file starting with "_" renders nothing by itself).
*/}}

{{/* Standard labels. Usage: include "setu.labels" (dict "root" $ "component" "web") */}}
{{- define "setu.labels" -}}
app.kubernetes.io/name: setu
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/version: {{ .root.Values.image.tag | trunc 12 | quote }}
app.kubernetes.io/part-of: setu
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end }}

{{/* Selector labels: never change after install (a Deployment's selector is immutable), so no version here. */}}
{{- define "setu.selector" -}}
app.kubernetes.io/name: setu
app.kubernetes.io/component: {{ .component }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end }}

{{/* The image, always by its immutable commit-SHA tag. */}}
{{- define "setu.image" -}}
{{ .Values.image.repository }}:{{ .Values.image.tag }}
{{- end }}

{{/*
Settings DERIVED from other values, merged into the ConfigMap with .Values.config. Written once here so web,
worker, beat and the migrate Job can never disagree.
*/}}
{{- define "setu.derivedConfig" -}}
DJANGO_ALLOWED_HOSTS: {{ .Values.host | quote }}
DJANGO_CSRF_TRUSTED_ORIGINS: {{ printf "https://%s" .Values.host | quote }}
SITE_URL: {{ printf "https://%s" .Values.host | quote }}
# Photo URLs: https://<host>/media/<key>, served by the gateway's /media/ route from the bucket (same origin as
# the shop, as with nginx in Compose).
MEDIA_DOMAIN: {{ printf "%s/media" .Values.host | quote }}
# setu-data's Services, by their short names (same namespace).
REDIS_URL: "redis://setu-redis:6379/0"
CELERY_BROKER_URL: "redis://setu-redis:6379/0"
S3_ENDPOINT_URL: "http://setu-seaweedfs:8333"
OTEL_RESOURCE_ATTRIBUTES: {{ printf "deployment.environment=%s" .Values.environment | quote }}
{{- end }}

{{/*
Where every app container gets its settings, in two parts:
  setu.appEnvFrom  whole objects: every key of this chart's ConfigMap and Secret becomes a variable
  setu.appEnv      single variables from two Secrets of the setu-data release (read by name, so the values exist
                   in one place only)
Both render only the LIST ITEMS; the template that uses them writes the `envFrom:` and `env:` keys itself and can add
its own items. Until Phase 16 one helper rendered the keys too, and web/worker/beat had their own `env:` above it:
two `env:` keys in one container. YAML keeps only the last one, so OTEL_SERVICE_NAME was dropped without any error.
*/}}
{{- define "setu.appEnvFrom" -}}
- configMapRef:
    name: setu-config
- secretRef:
    name: setu-secrets
{{- end }}

{{- define "setu.appEnv" -}}
# Made by CloudNativePG: postgresql://setu:<random>@setu-db-rw.<namespace>:5432/setu (decision D3).
- name: DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: setu-db-app
      key: uri
- name: S3_ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: setu-s3
      key: S3_ACCESS_KEY
- name: S3_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: setu-s3
      key: S3_SECRET_KEY
{{- end }}

{{/* Container hardening (the same flags Phase 12 tested with docker run). */}}
{{- define "setu.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end }}

{{/*
Pod template annotations: a hash of the config and secret templates. Change a setting → the hash changes → the
pod template changes → Kubernetes rolls out new pods that read the new values. (Environment variables are read
once at container start; without this, a changed ConfigMap would be ignored until pods restart by chance.)
*/}}
{{- define "setu.configChecksums" -}}
checksum/config: {{ include (print .Template.BasePath "/configmap.yaml") . | sha256sum }}
checksum/secrets: {{ include (print .Template.BasePath "/secret.yaml") . | sha256sum }}
{{- end }}

{{/*
Annotations that make an object a pre-install/pre-upgrade HOOK (decision D2). The migrate Job is a hook so it
runs BEFORE the new pods start; it needs the config and secrets, which would otherwise be created only after the
hooks. So they're hooks too, with a lower weight (created first). Trade-off: hook objects aren't part of the
release, so `helm uninstall` leaves them behind (harmless; the next install replaces them).
before-hook-creation: delete the previous copy just before creating the new one on the next upgrade.
*/}}
{{- define "setu.preHook" -}}
"helm.sh/hook": pre-install,pre-upgrade
"helm.sh/hook-weight": {{ .weight | quote }}
"helm.sh/hook-delete-policy": before-hook-creation
{{- end }}
