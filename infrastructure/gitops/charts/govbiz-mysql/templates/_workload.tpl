{{- define "govbiz.workload" -}}
Service:
  {{ .Values.profile }}:
    spec:
      clusterIP: None
      selector:
        app.kubernetes.io/name: {{ .Values.profile }}
      ports:
      - name: mysql
        port: 3306
        targetPort: mysql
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
          terminationGracePeriodSeconds: 60
          securityContext:
            runAsUser: 999
            runAsGroup: 999
            fsGroup: 999
            runAsNonRoot: true
            seccompProfile:
              type: RuntimeDefault
          {{- with .Values.nodeSelector }}
          nodeSelector: {{- toYaml . | nindent 12 }}
          {{- end }}
          containers:
          - name: mysql
            image: {{ .Values.image | quote }}
            {{- toYaml .Values.container | nindent 12 }}
            ports:
            - name: mysql
              containerPort: 3306
            securityContext:
              allowPrivilegeEscalation: false
              capabilities:
                drop:
                - ALL
            startupProbe:
              exec:
                command:
                - sh
                - -c
                - MYSQL_PWD="$MYSQL_PASSWORD" mysql -h 127.0.0.1 -u "$MYSQL_USER" "$MYSQL_DATABASE" -e "SELECT 1" >/dev/null
              periodSeconds: 5
              timeoutSeconds: 5
              failureThreshold: 60
            readinessProbe:
              exec:
                command:
                - sh
                - -c
                - MYSQL_PWD="$MYSQL_PASSWORD" mysql -h 127.0.0.1 -u "$MYSQL_USER" "$MYSQL_DATABASE" -e "SELECT 1" >/dev/null
              periodSeconds: 10
              timeoutSeconds: 5
            livenessProbe:
              tcpSocket:
                port: mysql
              periodSeconds: 15
              timeoutSeconds: 3
              failureThreshold: 5
            volumeMounts:
            - name: data
              mountPath: /var/lib/mysql
          volumes:
          - name: data
            persistentVolumeClaim:
              claimName: {{ get .Values.existingClaims .Values.profile | quote }}
{{- end -}}
