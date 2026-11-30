{{- define "axiom.labels" -}}
app.kubernetes.io/name: axiom
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "axiom.secretName" -}}
{{- if .Values.secrets.existingSecret -}}{{ .Values.secrets.existingSecret }}{{- else -}}{{ .Release.Name }}-secrets{{- end -}}
{{- end -}}

{{/* Env shared by the API Deployment and the migration Job. */}}
{{- define "axiom.commonEnv" -}}
- name: POSTGRES_PASSWORD
  valueFrom: { secretKeyRef: { name: {{ include "axiom.secretName" . }}, key: postgres-password } }
- name: DATABASE_URL
  value: "postgresql+asyncpg://{{ .Values.postgres.user }}:$(POSTGRES_PASSWORD)@{{ .Release.Name }}-postgres:5432/{{ .Values.postgres.db }}"
- name: CHROMA_URL
  value: "http://{{ .Release.Name }}-chromadb:8000"
- name: AXIOM_JWT_PRIVATE_KEY_PATH
  value: /run/axiom/jwt-private.pem
- name: AXIOM_JWT_PUBLIC_KEY_PATH
  value: /run/axiom/jwt-public.pem
- name: GITHUB_CLIENT_ID
  valueFrom: { secretKeyRef: { name: {{ include "axiom.secretName" . }}, key: github-client-id, optional: true } }
- name: GITHUB_CLIENT_SECRET
  valueFrom: { secretKeyRef: { name: {{ include "axiom.secretName" . }}, key: github-client-secret, optional: true } }
{{- range $k, $v := .Values.env }}
- name: {{ $k }}
  value: {{ $v | quote }}
{{- end }}
{{- end -}}

{{- define "axiom.keyVolume" -}}
- name: keys
  secret:
    secretName: {{ include "axiom.secretName" . }}
    items:
      - { key: jwt-private.pem, path: jwt-private.pem }
      - { key: jwt-public.pem, path: jwt-public.pem }
{{- end -}}

{{- define "axiom.securityContext" -}}
runAsNonRoot: true
runAsUser: 10001
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities: { drop: ["ALL"] }
seccompProfile: { type: RuntimeDefault }
{{- end -}}
