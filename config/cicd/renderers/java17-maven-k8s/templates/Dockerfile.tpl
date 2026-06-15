FROM ${base_image}

WORKDIR /app

COPY target/*.jar app.jar

EXPOSE ${container_port}

ENTRYPOINT ["java", "-jar", "app.jar"]
