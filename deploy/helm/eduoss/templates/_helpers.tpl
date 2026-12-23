{{- define "eduoss.fullname" -}}
{{ .Release.Name }}-eduoss
{{- end -}}

{{- define "eduoss.labels" -}}
app.kubernetes.io/name: eduoss
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}
