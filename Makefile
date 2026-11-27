.PHONY: test ui-test serve demo token doctor selftest scan rank check report cloud calibrate
export PYTHONPATH := src
test:
	python -m unittest discover -s tests -t . -v
ui-test:        ## needs Node 18+: runs the browser-less UI smoke test against a demo server
	cd tools && npm install --silent jsdom@24 && (cd .. && python -m unified serve --demo-data --port 43991 & echo $$! > /tmp/apex.pid) && sleep 6 && node ui_smoke.mjs live http://127.0.0.1:43991; kill `cat /tmp/apex.pid`
serve:
	python -m unified serve --open
demo:
	python -m unified serve --demo-data --open
token:
	python -m unified token --save
doctor:
	python -m unified doctor
selftest:
	python -m unified selftest
scan:
	python -m unified scan
rank:
	python -m unified rank --near
check:
	python -m unified check --discord
report:
	python -m unified report
cloud:
	python -m unified cloud-build --out site
calibrate:      ## false-discovery rate on pure noise
	python tools/calibrate_fdr.py 40 18
