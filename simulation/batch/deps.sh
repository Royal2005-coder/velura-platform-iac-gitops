#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
image=$(awk '/image: python@/ {print $2}' ../stage.yaml)
mkdir -p .runtime
cd .runtime
fetch(){
  if [[ ! -f $1 ]] || ! printf '%s  %s\n' "$2" "$1" | sha256sum -c - --status 2>/dev/null; then
    curl --retry 3 -fsSL "$3" -o "$1"
    printf '%s  %s\n' "$2" "$1" | sha256sum -c -
  fi
}
case $1 in
  flow)
    fetch constraints.txt 4b1a6a293768efc03620838398df4472eca38abdb3460aea53911111af20675f https://raw.githubusercontent.com/apache/airflow/constraints-2.10.5/constraints-3.12.txt
    docker run --rm --memory=340m --cpus=1 --cap-drop ALL --security-opt no-new-privileges -u "$(id -u):$(id -g)" -v "$PWD:/stage" "$image" pip install --disable-pip-version-check --no-cache-dir --no-compile -q --target /stage/flow -c /stage/constraints.txt apache-airflow==2.10.5
    ;;
  spark)
    fetch spark.tgz 9d1f22d994f60369228397e3479003ffe2dd736ba79165003246ff7bd48e2c73 https://files.pythonhosted.org/packages/ae/40/1414582f16c1d7b051c668c2e19c62d21a18bd181d944cb24f5ddbb2423f/pyspark-4.0.1.tar.gz
    mkdir -p spark/python java
    tar xzf spark.tgz --strip-components=2 -C spark pyspark-4.0.1/deps
    tar xzf spark.tgz --strip-components=1 -C spark/python pyspark-4.0.1/pyspark
    fetch java.tgz 5a092a0bc21de4c3d855480edd7945be9cfe157b38cdb84dac280511893bb009 https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.21.1%2B2/OpenJDK17U-jre_x64_linux_hotspot_17.0.21.1_2.tar.gz
    tar xzf java.tgz --strip-components=1 -C java
    fetch spark/jars/delta-storage-4.0.0.jar 9bdb9fb450f1e119eba53feb427f331b0d09072d26485b8273883ad72c9a2e1d https://repo.maven.apache.org/maven2/io/delta/delta-storage/4.0.0/delta-storage-4.0.0.jar
    fetch spark/jars/delta-spark_2.13-4.0.0.jar 538511702aae0ef6973a6a70af3d4543c9009f8edbed786a00737e2d3cd7f04e https://repo.maven.apache.org/maven2/io/delta/delta-spark_2.13/4.0.0/delta-spark_2.13-4.0.0.jar
    docker run --rm --memory=256m --cpus=1 --cap-drop ALL --security-opt no-new-privileges -u "$(id -u):$(id -g)" -v "$PWD:/stage" "$image" pip install --disable-pip-version-check --no-cache-dir --no-compile --no-deps -q --target /stage/spark/python delta-spark==4.0.0 numpy==2.2.6 py4j==0.10.9.9
    ;;
  *) exit 2;;
esac
