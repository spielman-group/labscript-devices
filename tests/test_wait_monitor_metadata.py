#####################################################################
#                                                                   #
# /tests/test_wait_monitor_metadata.py                              #
#                                                                   #
# Copyright 2026, JQI                                               #
# Author: Ian Spielman                                              #
#                                                                   #
# This file is part of labscript_devices, in the labscript suite    #
# (see http://labscriptsuite.org), and is licensed under the        #
# Simplified BSD License. See the license.txt file in the root of   #
# the project for the full license.                                 #
#                                                                   #
#####################################################################
import textwrap
from types import SimpleNamespace
from unittest import mock

import labscript_utils.h5_lock
import h5py
import numpy as np
from labscript_utils.connections import ConnectionTable

import labscript_devices.CiceroOpalKellyXEM3001.blacs_workers as cicero
from labscript_devices.NI_DAQmx.blacs_tabs import NI_DAQmxTab
import labscript_devices.PrawnBlaster.blacs_workers as prawn
from test_compile_device_tables import CompileTestCase


class WaitMonitorMetadataTests(CompileTestCase):
    def encodings(self):
        self.compile_the_shot()
        yield 'variable-length HDF5 text'
        # Re-encode only the wait attributes as fixed-length ASCII. Consumers get
        # bytes from h5py for these attributes and str from the compiler's format.
        with h5py.File(self.run_file, 'r+') as f:
            attrs = f['waits'].attrs
            for name, value in list(attrs.items()):
                attrs[name] = np.bytes_(value)
        yield 'fixed-length HDF5 text'


class NIWaitMonitorTests(WaitMonitorMetadataTests):
    shot = textwrap.dedent('''
        from labscript import DigitalOut, WaitMonitor, start, stop, wait
        from labscript_devices.DummyPseudoclock.labscript_devices import DummyPseudoclock
        from labscript_devices.NI_DAQmx.models.NI_PCIe_6363 import NI_PCIe_6363

        DummyPseudoclock(name='pseudoclock')
        NI_PCIe_6363(name='daq', parent_device=pseudoclock.clockline,
                    clock_terminal='/Dev1/PFI0', MAX_name='Dev1')
        WaitMonitor('monitor', daq, 'port0/line0', daq, 'ctr0',
                    daq, 'port1/line0', timeout_trigger_type='falling')
        DigitalOut('spare', daq, 'port0/line1')
        start()
        spare.go_low(0)
        wait('pause', 0.1)
        stop(0.2)
    ''')

    def test_wait_monitor_starts_with_the_configured_edge_and_terminals(self):
        for encoding in self.encodings():
            with self.subTest(encoding=encoding):
                table = ConnectionTable(self.run_file, exceptions_in_thread=False)
                workers = {}
                tab = SimpleNamespace(
                    settings={'connection_table': table}, device_name='daq',
                    MAX_name='Dev1', _DO={}, add_secondary_worker=mock.Mock(),
                    create_worker=lambda name, cls, kwargs: workers.update({name: kwargs}),
                )
                NI_DAQmxTab.initialise_workers(tab)
                tab.add_secondary_worker.assert_any_call('wait_monitor_worker')
                main = workers['main_worker']
                self.assertEqual(main['wait_timeout_device'], 'daq')
                self.assertEqual(main['wait_timeout_connection'], 'port1/line0')
                self.assertEqual(main['wait_timeout_rearm_value'], 1)
                monitor = workers['wait_monitor_worker']
                self.assertEqual(monitor['timeout_trigger_type'], 'falling')
                self.assertEqual(monitor['wait_acq_connection'], 'ctr0')
                self.assertEqual(monitor['wait_timeout_connection'], 'port1/line0')


class PrawnWaitMonitorTests(WaitMonitorMetadataTests):
    shot = textwrap.dedent('''
        from labscript import start, stop, wait
        from labscript_devices.PrawnBlaster.labscript_devices import PrawnBlaster

        PrawnBlaster(name='board')
        start()
        wait('pause', 0.1)
        stop(0.2)
    ''')

    def test_the_master_measures_its_internal_wait(self):
        for encoding in self.encodings():
            with self.subTest(encoding=encoding):
                worker = prawn.PrawnBlasterWorker.__new__(prawn.PrawnBlasterWorker)
                worker.num_pseudoclocks = 1
                worker.out_pins = [9]
                worker.send_command_ok = mock.Mock()
                worker.conn = mock.Mock()
                worker.conn.readline.side_effect = [b'ready\r\n', b'ok\r\n']
                with mock.patch.object(prawn, 'numpy', np, create=True):
                    worker.transition_to_buffered('board', self.run_file, {}, fresh=True)
                self.assertIsNotNone(worker.wait_table)
                self.assertEqual(list(worker.wait_table['label']), [b'pause'])


class CiceroWaitMonitorTests(WaitMonitorMetadataTests):
    shot = textwrap.dedent('''
        from labscript import start, stop, wait
        from labscript_devices.CiceroOpalKellyXEM3001.labscript_devices import (
            CiceroOpalKellyXEM3001,
        )

        CiceroOpalKellyXEM3001(name='board')
        start()
        wait('pause', 0.1)
        stop(0.2)
    ''')

    def test_the_master_measures_its_internal_wait(self):
        for encoding in self.encodings():
            with self.subTest(encoding=encoding):
                worker_class = cicero.CiceroOpalKellyXEM3001Worker
                worker = worker_class.__new__(worker_class)
                worker.dev = mock.Mock(NoError=0)
                worker.dev.ActivateTriggerIn.return_value = 0
                worker.dev.GetWireOutValue.return_value = 2
                worker.dev.WriteToPipeIn.side_effect = lambda address, data: len(data)
                with mock.patch.multiple(cicero, h5py=h5py, numpy=np, create=True):
                    worker.transition_to_buffered('board', self.run_file, {}, fresh=True)
                self.assertIsNotNone(worker.wait_table)
                self.assertEqual(list(worker.wait_table['label']), [b'pause'])
