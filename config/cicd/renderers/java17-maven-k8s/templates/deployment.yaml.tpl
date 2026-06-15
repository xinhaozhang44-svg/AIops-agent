apiVersion: apps/v1
kind: Deployment
metadata:
  name: ${project_name}
  labels:
    app: ${project_name}
spec:
  replicas: ${replicas}
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  selector:
    matchLabels:
      app: ${project_name}
  template:
    metadata:
      labels:
        app: ${project_name}
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/path: "${metrics_path}"
        prometheus.io/port: "${container_port}"
    spec:
      containers:
        - name: ${project_name}
          image: ${IMAGE_REGISTRY}/${IMAGE_NAME}:${IMAGE_TAG}
          ports:
            - containerPort: ${container_port}
              protocol: TCP
          resources:
            requests:
              cpu: "${cpu_request}"
              memory: "${memory_request}"
            limits:
              cpu: "${cpu_limit}"
              memory: "${memory_limit}"
          livenessProbe:
            httpGet:
              path: ${health_check_path}
              port: ${container_port}
            initialDelaySeconds: 30
            periodSeconds: 10
          readinessProbe:
            httpGet:
              path: ${health_check_path}
              port: ${container_port}
            initialDelaySeconds: 15
            periodSeconds: 5
