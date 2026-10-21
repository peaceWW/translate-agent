pipeline {
    agent any
    environment {
        PATH = "/opt/academic-translate-tools/bin:/opt/nodejs/bin:${env.PATH}"
        SYSTEMD_PREINSTALLED = 'true'
        UV_DEFAULT_INDEX = 'https://pypi.tuna.tsinghua.edu.cn/simple'
        UV_HTTP_TIMEOUT = '60'
    }
    options {
        disableConcurrentBuilds()
        skipDefaultCheckout(true)
        buildDiscarder(logRotator(numToKeepStr: '15', artifactNumToKeepStr: '5'))
        timeout(time: 60, unit: 'MINUTES')
    }
    parameters {
        booleanParam(name: 'DEPLOY', defaultValue: true, description: '构建并部署到当前 Linux 节点；关闭则仅构建测试')
        string(name: 'TARGET_HOST', defaultValue: 'sh-AI-WS121', description: '部署前核对主机名，防止部署到错误节点')
        string(name: 'APP_PORT', defaultValue: '9011', description: '仅回环后端端口；HTTPS9010由Nginx提供')
        string(name: 'PYTHON_BIN', defaultValue: 'python3.13', description: '节点上的 Python 3.13 可执行程序')
    }
    stages {
        stage('获取代码') { steps { checkout scm } }
        stage('环境检查') { steps { sh 'bash scripts/jenkins.sh check' } }
        stage('构建与测试') { steps { sh 'bash scripts/jenkins.sh build' } }
        stage('归档发布包') {
            steps { archiveArtifacts artifacts: 'ci-output/*.tar.gz,ci-output/*.sha256', fingerprint: true }
        }
        stage('部署与健康检查') {
            when { expression { params.DEPLOY } }
            steps { sh 'bash scripts/jenkins.sh deploy' }
        }
    }
    post {
        always { archiveArtifacts artifacts: 'ci-output/*.log', allowEmptyArchive: true }
        failure { echo '流水线失败，请检查阶段日志；若新版本启动检查失败，部署脚本会尝试恢复旧版本。' }
    }
}
