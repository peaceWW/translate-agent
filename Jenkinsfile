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
        string(name: 'UAT_APP_ROOT', defaultValue: '/software_team/app', description: 'UAT 应用父目录，实际目录为其下 academic-translate')
        string(name: 'PRD_DEPLOY_HOST', defaultValue: '10.1.5.220', description: '生产部署主机')
        string(name: 'PRD_DEPLOY_USER', defaultValue: 'webmaster', description: '生产部署 SSH 用户')
        string(name: 'PRD_APP_ROOT', defaultValue: '/home/webmaster/app', description: '生产应用父目录，实际目录为其下 academic-translate')
        string(name: 'PRD_SSH_CREDENTIAL_ID', defaultValue: 'prd-220-webmaster', description: '生产 SSH 用户名口令凭据')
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
            steps {
                script {
                    if (env.JOB_NAME.startsWith('prd/')) {
                        def host = params.PRD_DEPLOY_HOST ?: '10.1.5.220'
                        def root = params.PRD_APP_ROOT ?: '/home/webmaster/app'
                        def cred = params.PRD_SSH_CREDENTIAL_ID ?: 'prd-220-webmaster'
                        if (!(host ==~ /[A-Za-z0-9._-]+/) || !(root ==~ /\/[A-Za-z0-9._\/-]+/)) {
                            error('生产部署主机或目录无效')
                        }
                        withCredentials([usernamePassword(credentialsId: cred, usernameVariable: 'DEPLOY_SSH_USER', passwordVariable: 'DEPLOY_SSH_PASSWORD')]) {
                            sh """
                                export DEPLOY_SSH="\$DEPLOY_SSH_USER@${host}"
                                export APP_HOME='${root}/academic-translate'
                                export TARGET_HOST='${host}'
                                export SYSTEMD_PREINSTALLED=false
                                bash scripts/jenkins.sh deploy
                            """
                        }
                    } else {
                        sh '''
                            export APP_HOME="${UAT_APP_ROOT:-/software_team/app}/academic-translate"
                            bash scripts/jenkins.sh deploy
                        '''
                    }
                }
            }
        }
    }
    post {
        always { archiveArtifacts artifacts: 'ci-output/*.log', allowEmptyArchive: true }
        failure { echo '流水线失败，请检查阶段日志；若新版本启动检查失败，部署脚本会尝试恢复旧版本。' }
    }
}
