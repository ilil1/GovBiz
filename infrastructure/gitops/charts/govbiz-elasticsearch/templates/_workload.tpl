{{- define "govbiz.workload" -}}
Service:
  {{ .Values.profile }}:
    spec:
      clusterIP: None
      selector:
        app.kubernetes.io/name: {{ .Values.profile }}
      ports:
      - name: store
        port: 9200
        targetPort: store
StatefulSet:
  {{ .Values.profile }}:
    spec:
      serviceName: {{ .Values.profile }}
      replicas: 1
      persistentVolumeClaimRetentionPolicy:
        whenDeleted: Retain
        whenScaled: Retain
      selector:
        matchLabels:
          app.kubernetes.io/name: {{ .Values.profile }}
      template:
        metadata:
          labels:
            app.kubernetes.io/name: {{ .Values.profile }}
        spec:
          automountServiceAccountToken: false
          securityContext:
            runAsNonRoot: true
            runAsUser: 1000
            runAsGroup: 1000
            fsGroup: 1000
            seccompProfile:
              type: RuntimeDefault
          {{- with .Values.nodeSelector }}
          nodeSelector: {{- toYaml . | nindent 12 }}
          {{- end }}
          containers:
          - name: {{ .Values.profile }}
            image: {{ .Values.image | quote }}
            {{- toYaml .Values.container | nindent 12 }}
            imagePullPolicy: IfNotPresent
            ports:
            - name: store
              containerPort: 9200
            securityContext:
              allowPrivilegeEscalation: false
              capabilities:
                drop:
                - ALL
            startupProbe:
              tcpSocket:
                port: store
              periodSeconds: 5
              failureThreshold: 90
            readinessProbe:
              tcpSocket:
                port: store
              periodSeconds: 5
            livenessProbe:
              tcpSocket:
                port: store
              periodSeconds: 15
              failureThreshold: 5
            volumeMounts:
            - name: data
              mountPath: /usr/share/{{ .Values.profile }}/data
          volumes:
          - name: data
            persistentVolumeClaim:
              claimName: {{ get .Values.existingClaims .Values.profile | quote }}
{{- end -}}
