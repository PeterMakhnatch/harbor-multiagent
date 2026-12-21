FROM --platform=linux/amd64 {image}
ENV GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null
COPY Dockerfile overlays* /opt/asyncodebench/
WORKDIR /workspace/repo
RUN git -c core.hooksPath=/dev/null init -q . \
 && git -c core.hooksPath=/dev/null fetch -q --depth 1 https://github.com/commit-0/{source[repository]}.git {source[base_sha]} \
 && git -c core.hooksPath=/dev/null checkout -q -b asyncodebench FETCH_HEAD \
 && for patch in /opt/asyncodebench/*.patch; do [ ! -e "$patch" ] || git -c core.hooksPath=/dev/null apply "$patch" || exit 1; done \
 && git -c core.hooksPath=/dev/null add -f . \
 && git -c core.hooksPath=/dev/null -c user.name=AsynCodeBench -c user.email=asyncodebench@example.com commit -q --allow-empty -m base \
 && python -m pip install -q -e . pytest-json-report pytest-cov
