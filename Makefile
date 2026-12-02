#/***************************************************************************
# QGisImajnetPlugin
#
#
#							 -------------------
#		begin				: 2018-06-20
#		git sha				: $Format:%H$
#		copyright			: (C) 2018 by Imajing
#		email				: support@imajnet.net
# ***************************************************************************/
#
#/***************************************************************************
# *																		 *
# *   This program is free software; you can redistribute it and/or modify  *
# *   it under the terms of the GNU General Public License as published by  *
# *   the Free Software Foundation; either version 2 of the License, or	 *
# *   (at your option) any later version.								   *
# *																		 *
# ***************************************************************************/

#################################################
# Edit the following to match your sources lists
#################################################

VERSION=2.0.0
QGIS_VERSION ?= $(shell python3 -c "from qgis.core import Qgis; print(str(Qgis.QGIS_VERSION).split('-')[0])" 2>/dev/null || echo unknown)
BUILD_DATE := $(shell date '+%Y-%m-%d %H:%M')
BUILD_DATE_FILE := $(shell printf '%s' '$(BUILD_DATE)' | tr ' :' '__')

#Add iso code for any locales you want to support here (space separated)
# default is no locales
# LOCALES = af
LOCALES = fr es

# If locales are enabled, set the name of the lrelease binary on your system. If
# you have trouble compiling the translations, you may have to specify the full path to
# lrelease
LRELEASE ?= lrelease


# translation
SOURCES = \
	__init__.py \
	qgis_imajnet_plugin.py ui/qgis_imajnet_plugin_dockwidget.py

#based on PLUGINVARIANT we determine the final name of the plugin
PLUGINVARIANT ?= dev
ifeq ($(PLUGINVARIANT),release)
PLUGINNAME ?= imajnet-qgis-plugin
QGIS_PLUGIN_VARIANT =
else
PLUGINNAME ?= imajnet-qgis-plugin-$(PLUGINVARIANT)
QGIS_PLUGIN_VARIANT ?= $(PLUGINVARIANT)
endif

SERVER_ENV_DEFAULT ?= test
DEFAULT_LOG_LEVEL ?= 4

EXTRAS = metadata.txt

EXTRA_DIRS = resources

COMPILED_RESOURCE_FILES = resources.py

PEP8EXCLUDE=pydev,resources.py,conf.py,third_party,ui

PY_COPY= $(filter-out plugin_upload.py,$(wildcard *.py))

#################################################
# Normally you would not need to edit below here
#################################################

HELP = help/build/html

PLUGIN_UPLOAD = ./plugin_upload.py

RESOURCE_SRC=$(shell grep '^ *<file' resources.qrc | sed 's@</file>@@g;s/.*>//g' | tr '\n' ' ')

BUILD_DIR=bin

default: gen_sources

gen_sources:
	python3 ../scripts/generate_version_info.py --version $(VERSION) --build-date "$(BUILD_DATE)"

compile: $(COMPILED_RESOURCE_FILES) gen_sources

RCC ?= /usr/lib/qt6/libexec/rcc

%.py : %.qrc $(RESOURCES_SRC)
	$(RCC) -g python -o $*.py $<
	sed -i 's/^from PySide6 import QtCore/from qgis.PyQt import QtCore/' $*.py

%.qm : %.ts
	$(LRELEASE) $<

webapp: compile transcompile
	mkdir -p resources/webapp
	cp -R ../qgis-webapp/build/. resources/webapp/
	python3 ../scripts/generate_version_info.py --version $(VERSION) --build-date "$(BUILD_DATE)"
	cp -f ../qgis-webapp/public/Version.json resources/webapp/Version.json

test: compile transcompile
	@echo
	@echo "----------------------"
	@echo "Regression Test Suite"
	@echo "----------------------"

	@# Preceding dash means that make will continue in case of errors
	@-export PYTHONPATH=`pwd`:$(PYTHONPATH); \
		export QGIS_DEBUG=0; \
		export QGIS_LOG_FILE=/dev/null; \
		nosetests -v --with-id --with-coverage --cover-package=. \
		3>&1 1>&2 2>&3 3>&- || true
	@echo "----------------------"
	@echo "If you get a 'no module named qgis.core error, try sourcing"
	@echo "the helper script we have provided first then run make test."
	@echo "e.g. source run-env-linux.sh <path to qgis install>; make test"
	@echo "----------------------"

deploy: compile doc transcompile webapp
	@echo
	@echo "------------------------------------------"
	@echo "Deploying plugin to your .qgis2 directory."
	@echo "------------------------------------------"
	# The deploy  target only works on unix like operating system where
	# the Python plugin directory is located at:
	# $HOME/$(QGISDIR)/python/plugins
	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/bridge
	cp -vf bridge/*.py $(BUILD_DIR)/$(PLUGINNAME)/bridge

	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/creation
	cp -vf creation/*.py $(BUILD_DIR)/$(PLUGINNAME)/creation

	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/layer_tree
	cp -vf layer_tree/*.py $(BUILD_DIR)/$(PLUGINNAME)/layer_tree

	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/projection
	cp -vf projection/*.py $(BUILD_DIR)/$(PLUGINNAME)/projection

	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/browser/webview
	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/browser/app_browser
	cp -vf browser/*.py $(BUILD_DIR)/$(PLUGINNAME)/browser
	cp -vf browser/webview/*.py $(BUILD_DIR)/$(PLUGINNAME)/browser/webview
	cp -vf browser/app_browser/*.py $(BUILD_DIR)/$(PLUGINNAME)/browser/app_browser

	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/map
	cp -vf map/*.py $(BUILD_DIR)/$(PLUGINNAME)/map

	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/ui
	cp -vf ui/*.py $(BUILD_DIR)/$(PLUGINNAME)/ui
	cp -vf ui/*.ui $(BUILD_DIR)/$(PLUGINNAME)/ui

	mkdir -p $(BUILD_DIR)/$(PLUGINNAME)/utils
	cp -vf utils/*.py $(BUILD_DIR)/$(PLUGINNAME)/utils

	cp -vf $(PY_COPY) $(BUILD_DIR)/$(PLUGINNAME)/

	# Disables vite schema proxy used in dev. Tells webview to use static html file
	# instead of localhost for vite with the app scheme/proxy - imajnet-plugin://qgis/.
	sed -i 's/^IMAJNET_USE_VITE_PROXY = True/IMAJNET_USE_VITE_PROXY = False/' $(BUILD_DIR)/$(PLUGINNAME)/imajnet_config.py
	sed -i 's/^SERVER_ENV_DEFAULT = ".*"/SERVER_ENV_DEFAULT = "$(SERVER_ENV_DEFAULT)"/' $(BUILD_DIR)/$(PLUGINNAME)/ui/dev_mode_menu.py
	sed -i 's/^DEFAULT_LOG_LEVEL = [0-9].*/DEFAULT_LOG_LEVEL = $(DEFAULT_LOG_LEVEL)/' $(BUILD_DIR)/$(PLUGINNAME)/utils/imajnet_log.py

	cp -vf $(COMPILED_RESOURCE_FILES) $(BUILD_DIR)/$(PLUGINNAME)
	cp -vf $(EXTRAS) $(BUILD_DIR)/$(PLUGINNAME)
	cp -vfr i18n $(BUILD_DIR)/$(PLUGINNAME)
	# Copy extra directories if any
	@$(foreach EXTRA_DIR,$(EXTRA_DIRS), cp -R $(EXTRA_DIR) $(BUILD_DIR)/$(PLUGINNAME)/;)

	# stamp plugin + QGIS versions in metadata.txt
	cd $(BUILD_DIR)/$(PLUGINNAME); \
		sed -i \
			-e 's/QGIS_PLUGIN_VARIANT/$(QGIS_PLUGIN_VARIANT)/g' \
			-e 's/version=VERSION/version=$(VERSION)/g' \
			metadata.txt



# The dclean target removes compiled python files from plugin directory
# also deletes any .git entry
dclean:
	@echo
	@echo "-----------------------------------"
	@echo "Removing any compiled python files."
	@echo "-----------------------------------"
	find $(BUILD_DIR)/$(PLUGINNAME) -iname "*.pyc" -delete
	find $(BUILD_DIR)/$(PLUGINNAME) -iname ".git" -prune -exec rm -Rf {} \;


derase:
	@echo
	@echo "-------------------------"
	@echo "Removing deployed plugin."
	@echo "-------------------------"
	rm -Rf $(BUILD_DIR)/$(PLUGINNAME)

zip: deploy dclean
	@echo
	@echo "---------------------------"
	@echo "Creating plugin zip bundle."
	@echo "---------------------------"
	# The zip target deploys the plugin and creates a zip file with the deployed
	# content. You can then upload the zip file on http://plugins.qgis.org
	rm -f $(PLUGINNAME).zip
	cd $(BUILD_DIR); zip -9r $(PLUGINNAME)_$(VERSION)_$(BUILD_DATE_FILE).zip $(PLUGINNAME)

#package: compile
#	# Create a zip package of the plugin named $(PLUGINNAME).zip.
#	# This requires use of git (your plugin development directory must be a
#	# git repository).
#	# To use, pass a valid commit or tag as follows:
#	#   make package VERSION=Version_0.3.2
#	@echo
#	@echo "------------------------------------"
#	@echo "Exporting plugin to zip package.	"
#	@echo "------------------------------------"
#	rm -f $(PLUGINNAME).zip
#	git archive --prefix=$(PLUGINNAME)/ -o $(BUILD_DIR)/$(PLUGINNAME).zip $(VERSION)
#	echo "Created package: $(BUILD_DIR)/$(PLUGINNAME)_$(VERSION)_$(BUILD_DATE_FILE).zip"

upload: zip
	@echo
	@echo "-------------------------------------"
	@echo "Uploading plugin to QGIS Plugin repo."
	@echo "-------------------------------------"
	@echo "would be uploading $(BUILD_DIR)/$(PLUGINNAME)_$(VERSION)_$(BUILD_DATE_FILE).zip"
	$(PLUGIN_UPLOAD) --username=$(OS_GEO_UID) --password=$(OS_GEO_PASSWORD) $(BUILD_DIR)/$(PLUGINNAME)_$(VERSION)_$(BUILD_DATE_FILE)_DUMMY.zip

transup:
	@echo
	@echo "------------------------------------------------"
	@echo "Updating translation files with any new strings."
	@echo "------------------------------------------------"
	chmod +x scripts/update-strings.sh
	scripts/update-strings.sh $(LOCALES)

transcompile:
	@echo
	@echo "----------------------------------------"
	@echo "Compiled translation files to .qm files."
	@echo "----------------------------------------"
	chmod +x scripts/compile-strings.sh
	scripts/compile-strings.sh "$(LRELEASE)" $(LOCALES)

transclean:
	@echo
	@echo "------------------------------------"
	@echo "Removing compiled translation files."
	@echo "------------------------------------"
	rm -f i18n/*.qm

clean:
	@echo
	@echo "------------------------------------"
	@echo "Removing uic and rcc generated files"
	@echo "------------------------------------"
	rm -f $(COMPILED_UI_FILES) $(COMPILED_RESOURCE_FILES)
	rm -Rf $(BUILD_DIR)
	rm -Rf resources/ImajnetLib

doc:
	@echo
	@echo "------------------------------------"
	@echo "Building documentation using sphinx."
	@echo "------------------------------------"
#DODO: does not kowk
#cd help; make html

pylint:
	@echo
	@echo "-----------------"
	@echo "Pylint violations"
	@echo "-----------------"
	@pylint --reports=n --rcfile=pylintrc . || true
	@echo
	@echo "----------------------"
	@echo "If you get a 'no module named qgis.core' error, try sourcing"
	@echo "the helper script we have provided first then run make pylint."
	@echo "e.g. source run-env-linux.sh <path to qgis install>; make pylint"
	@echo "----------------------"


# Run pep8 style checking
#http://pypi.python.org/pypi/pep8
pep8:
	@echo
	@echo "-----------"
	@echo "PEP8 issues"
	@echo "-----------"
	@pep8 --repeat --ignore=E203,E121,E122,E123,E124,E125,E126,E127,E128 --exclude $(PEP8EXCLUDE) . || true
	@echo "-----------"
	@echo "Ignored in PEP8 check:"
	@echo $(PEP8EXCLUDE)
