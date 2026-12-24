{{- /* Adapted from kube-tower's _helpers.tpl */ -}}
{{- define "kube-power.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "kube-power.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else if contains (include "kube-power.name" .) .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name (include "kube-power.name" .) | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}

{{- define "kube-power.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{ include "kube-power.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "kube-power.selectorLabels" -}}
app.kubernetes.io/name: {{ include "kube-power.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "kube-power.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "kube-power.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{- /* Cluster Secrets of .Values.clusters, read by name: existing ones and the ones the chart creates. */ -}}
{{- define "kube-power.clusterSecretNames" -}}
{{- $names := list }}
{{- range .Values.clusters }}
{{- if .existingSecret }}
{{- $names = append $names .existingSecret }}
{{- else if .name }}
{{- $names = append $names (printf "%s-cluster-%s" (include "kube-power.fullname" $) .name) }}
{{- end }}
{{- end }}
{{- toJson $names }}
{{- end }}

{{- define "kube-power.oidcSecretName" -}}
{{- .Values.auth.oidc.existingSecret }}
{{- end }}

{{- define "kube-power.authSecretName" -}}
{{- .Values.auth.existingSecret | default (printf "%s-auth" (include "kube-power.fullname" .)) }}
{{- end }}

{{- define "kube-power.historyConfigMapName" -}}kube-power-history{{- end }}

{{- define "kube-power.dexSelectorLabels" -}}
app.kubernetes.io/name: {{ include "kube-power.name" . }}-dex
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "kube-power.dexUrl" -}}
{{- printf "http://%s-dex:5556" (include "kube-power.fullname" .) }}
{{- end }}

{{- define "kube-power.dexIssuer" -}}
{{- if not .Values.auth.enabled }}
{{- fail "dex.enabled needs auth.enabled=true (and auth.url)" }}
{{- end }}
{{- $url := required "dex.enabled needs auth.url: the URL users open kube-power with" .Values.auth.url }}
{{- printf "%s/api/dex" (trimSuffix "/" $url) }}
{{- end }}

{{- define "kube-power.ntfySelectorLabels" -}}
app.kubernetes.io/name: {{ include "kube-power.name" . }}-ntfy
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- /* notifications.targets, then the ntfy of the chart, reached by its Service. */ -}}
{{- define "kube-power.notificationTargets" -}}
{{- $targets := (.Values.notifications).targets | default list }}
{{- if (.Values.ntfy).enabled }}
{{- $target := dict "name" "ntfy" "type" "ntfy" "url" (printf "http://%s-ntfy" (include "kube-power.fullname" .)) "topic" (.Values.ntfy.topic | default "kube-power") }}
{{- with .Values.ntfy.existingSecret }}
{{- $target = merge $target (dict "existingSecret" . "tokenKey" "token") }}
{{- end }}
{{- with .Values.ntfy.priorities }}
{{- $target = merge $target (dict "priorities" .) }}
{{- end }}
{{- $targets = append $targets $target }}
{{- end }}
{{- toJson $targets }}
{{- end }}
