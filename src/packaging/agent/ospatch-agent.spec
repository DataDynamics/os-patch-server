# bin/build-agent.sh가 agent_version, el, python_path, python_dep, srcroot, binroot를 전달한다.
%global __os_install_post %{nil}
%global debug_package %{nil}
# 빌드 서버의 기본 압축 방식(zstd 등)은 EL7 rpm이 읽지 못할 수 있다.
%global _binary_payload w6.gzdio
%global _binary_filedigest_algorithm 8

Name:           ospatch-agent
Version:        %{agent_version}
Release:        1.el%{el}
Summary:        OS Patch Server agent
License:        Proprietary
BuildArch:      noarch
AutoReqProv:    no
Requires:       %{python_dep}
Requires:       rpm
Requires:       systemd
Requires:       bash

%description
Agent that reports inventory to OS Patch Server.

%install
install -d %{buildroot}/usr/lib/ospatch-agent/ospatch_agent
install -d %{buildroot}/usr/lib/ospatch-agent/bin
install -d %{buildroot}/usr/bin %{buildroot}/usr/lib/systemd/system
install -d -m 0755 %{buildroot}/etc/ospatch
install -d -m 0700 %{buildroot}/var/lib/ospatch
install -m 0644 %{srcroot}/ospatch_agent/*.py %{buildroot}/usr/lib/ospatch-agent/ospatch_agent/
install -m 0644 %{srcroot}/packaging/agent/__main__.py %{buildroot}/usr/lib/ospatch-agent/
install -m 0644 %{srcroot}/packaging/agent/ospatch-agent.service %{buildroot}/usr/lib/systemd/system/
install -m 0644 %{binroot}/agent-common.sh %{buildroot}/usr/lib/ospatch-agent/bin/
for name in start stop restart status; do
    install -m 0755 %{binroot}/agent-$name.sh %{buildroot}/usr/lib/ospatch-agent/bin/
done
cat > %{buildroot}/usr/bin/ospatch-agent <<'EOF'
#!/bin/sh
export PYTHONIOENCODING=utf-8
exec %{python_path} -s -B /usr/lib/ospatch-agent "$@"
EOF
chmod 0755 %{buildroot}/usr/bin/ospatch-agent

%post
systemctl daemon-reload >/dev/null 2>&1 || :

%preun
if [ $1 -eq 0 ]; then
    systemctl disable --now ospatch-agent.service >/dev/null 2>&1 || :
fi

%postun
systemctl daemon-reload >/dev/null 2>&1 || :
if [ $1 -ge 1 ]; then
    systemctl try-restart ospatch-agent.service >/dev/null 2>&1 || :
fi

%files
%defattr(-,root,root,-)
/usr/lib/ospatch-agent
/usr/bin/ospatch-agent
/usr/lib/systemd/system/ospatch-agent.service
%dir /etc/ospatch
%dir %attr(0700,root,root) /var/lib/ospatch
