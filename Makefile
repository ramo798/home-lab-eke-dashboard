# ローカル開発・テスト用の安全な Docker 実行ターゲット
#
# - deploy.sh が作る linux/amd64 イメージを Apple Silicon Mac 上で使い回すと
#   Rosetta エミュレーション経由になるため、テスト用にはホストのネイティブ
#   アーキテクチャで :local-test イメージをビルドする。
# - 単発コンテナは必ず --rm --init とコンテナ内 timeout を付け、
#   ハングやホスト側 CLI 切断時にも暴走コンテナが残らないようにする。

WEB_TEST_IMAGE ?= eke-dashboard/web:local-test
PIYOLOG_TEST_IMAGE ?= eke-dashboard/piyolog:local-test
TEST_TIMEOUT_SECONDS ?= 120
SAMPLE_TIMEOUT_SECONDS ?= 60

.PHONY: test test-web test-piyolog sample-web

test: test-web test-piyolog

test-web:
	docker build -t "$(WEB_TEST_IMAGE)" ./web
	docker run --rm --init "$(WEB_TEST_IMAGE)" \
		timeout -k 5 "$(TEST_TIMEOUT_SECONDS)" python -m pytest tests -v

test-piyolog:
	docker build -t "$(PIYOLOG_TEST_IMAGE)" ./collectors/piyolog
	docker run --rm --init "$(PIYOLOG_TEST_IMAGE)" \
		timeout -k 5 "$(TEST_TIMEOUT_SECONDS)" python -m pytest tests -v

sample-web:
	docker build -t "$(WEB_TEST_IMAGE)" ./web
	docker run --rm --init -v "$(CURDIR)/web:/work" "$(WEB_TEST_IMAGE)" \
		timeout -k 5 "$(SAMPLE_TIMEOUT_SECONDS)" python /work/scripts/generate_sample.py
