"""PulseBlaster clock edges at the NovaTech's table times."""
import textwrap
from unittest import mock

import labscript_utils.h5_lock
import h5py
import numpy as np
from labscript import LabscriptError
from labscript_utils.connections import ConnectionTable
from labscript_devices.NovaTechDDS9M.runviewer_parsers import NovaTechDDS9MParser
from labscript_devices.PulseBlaster import blacs_workers
from labscript_devices.PulseBlasterUSB.runviewer_parsers import PulseBlasterUSBParser

from test_compile_device_tables import CompileTestCase


class NovaTechClockTests(CompileTestCase):
    shot = textwrap.dedent(
        """
        from labscript import ClockLine, DDS, DigitalOut, start, stop, wait
        from labscript_devices.NovaTechDDS9M.labscript_devices import NovaTechDDS9M
        from labscript_devices.PulseBlasterUSB.labscript_devices import PulseBlasterUSB
        from labscript_devices.NI_DAQmx.models.NI_PCI_6534 import NI_PCI_6534

        PulseBlasterUSB('pb', programming_scheme='pb_stop_programming/STOP')
        ClockLine('ts', pb.pseudoclock, 'flag 21')
        ClockLine('sync_line', pb.pseudoclock, 'flag 20')
        ClockLine('ni_line', pb.pseudoclock, 'flag 19')
        NovaTechDDS9M('nt', ts, update_mode='asynchronous')
        NovaTechDDS9M('sync_nt', sync_line, synchronous_first_line_repeat=True)
        NI_PCI_6534('ni', ni_line, clock_terminal='/ni/PFI0')
        DDS('tone', nt, 'dds 0')
        DDS('sync_tone', sync_nt, 'dds 0')
        DigitalOut('marker', ni, 'port0/line0')
        DigitalOut('spare', ni, 'port0/line1')
        DigitalOut('direct', pb.direct_outputs, 'flag 1')
        start()
        tone.setfreq(0, 50e3)
        tone.setfreq(200e-6, 60e3)
        sync_tone.setfreq(0, 20e3)
        sync_tone.setfreq(200e-6, 30e3)
        marker.go_high(0)
        marker.go_low(200e-6)
        direct.go_high(400e-6)
        wait('pause', 1e-3)
        stop(2e-3)
        """
    )

    def test_only_the_asynchronous_clock_falls_at_each_tick(self):
        self.compile_the_shot()
        table = ConnectionTable(self.run_file)
        parser = PulseBlasterUSBParser(self.run_file, table.find_by_name('pb'))
        traces = {}

        def add_trace(name, trace, *args):
            traces[name] = trace

        clocks = parser.get_traces(add_trace)
        times, ts = traces['ts']
        np.testing.assert_array_equal(ts, 1 - traces['ni_line'][1])
        np.testing.assert_array_equal(ts, 1 - traces['sync_line'][1])
        np.testing.assert_allclose(times[np.diff(ts, prepend=1) == -1], [0, .0002, .001, .002])
        with h5py.File(self.run_file, 'r') as f:
            program = f['devices/pb/PULSE_PROGRAM'][:]
        self.assertTrue(program[-1]['flags'] & (1 << 21))
        wait_flags = program['flags'][program['inst'] == 8]
        self.assertEqual(len(wait_flags), 1)
        self.assertTrue(wait_flags[0] & (1 << 21))

        # Runviewer displays the physical clock but advances each table at t=0.
        for device, line, output, freqs in (
            ('nt', 'ts', 'tone_freq', [50e3, 60e3, 60e3, 60e3]),
            ('sync_nt', 'sync_line', 'sync_tone_freq', [20e3, 30e3, 30e3, 30e3]),
        ):
            parser = NovaTechDDS9MParser(self.run_file, table.find_by_name(device))
            parser.get_traces(add_trace, clocks[line])
            ticks, values = traces[output]
            np.testing.assert_allclose(ticks, [0, .0002, .001, .002])
            np.testing.assert_array_equal(values, np.array(freqs) * 10)


class FixedPulseWidthTests(CompileTestCase):
    shot = NovaTechClockTests.shot.replace("programming_scheme=", "pulse_width=2e-6, programming_scheme=")

    def test_the_width_is_the_active_time_for_both_polarities(self):
        self.compile_the_shot()
        with h5py.File(self.run_file, 'r') as f:
            program = f['devices/pb/PULSE_PROGRAM'][2:4]
        np.testing.assert_array_equal((program['flags'] >> 21) & 1, [0, 1])
        np.testing.assert_array_equal((program['flags'] >> 19) & 1, [1, 0])
        self.assertAlmostEqual(program[0]['length'], 2000)


class MixedClockTests(CompileTestCase):
    shot = NovaTechClockTests.shot.replace("'sync_nt', sync_line", "'sync_nt', ts")

    def test_mixed_edges_require_separate_lines(self):
        with self.assertRaisesRegex(LabscriptError, 'rising and falling'):
            self.compile_the_shot()


class SharedFlagTests(MixedClockTests):
    shot = NovaTechClockTests.shot.replace('flag 19', 'flag 21')


class PulseBlasterPreambleTests(CompileTestCase):
    shot = NovaTechClockTests.shot
    worker_class = blacs_workers.PulseBlasterBaseWorker
    n_flags = 24
    ts_flag = 21
    scheme = 'pb_stop_programming/STOP'

    def test_the_first_tick_falls_even_with_a_low_front_panel_value(self):
        self.compile_the_shot()
        worker = self.worker_class.__new__(self.worker_class)
        worker.programming_scheme = self.scheme
        worker.n_flags = self.n_flags
        worker.smart_cache = {}
        front = {f'flag {i}': i == 1 for i in range(self.n_flags)}
        for i in range(2):
            front[f'dds {i}'] = dict(freq=0, amp=0, phase=0, gate=False)

        # Record what would go to SpinAPI without initialising a board.
        api = mock.Mock()
        with mock.patch.dict(vars(blacs_workers), dict(
            h5py=h5py, WAIT=8, CONTINUE=0, PULSE_PROGRAM=0,
            pb_inst_pbonly=api.inst, pb_inst_dds2=api.inst, pb_stop=api.stop,
            pb_start_programming=api.start, pb_stop_programming=api.finish,
            pb_select_dds=api.select, program_freq_regs=api.freq,
            program_phase_regs=api.phase, program_amp_regs=api.amp,
        )):
            worker.transition_to_buffered('pb', self.run_file, front, True)

        flags = [call.args[-4] for call in api.inst.call_args_list]
        mask = 1 << self.ts_flag
        initial = mask | (1 << 1)
        self.assertEqual(int(flags[1][::-1], 2), initial)
        if self.scheme == 'pb_start/BRANCH':
            self.assertEqual(flags[0], flags[-1])
        else:
            self.assertEqual(int(flags[0][::-1], 2), initial)
        self.assertFalse(flags[2] & mask)
        self.assertTrue(flags[-1] & mask)


class DDSPreambleTests(PulseBlasterPreambleTests):
    scheme = 'pb_start/BRANCH'
    worker_class = blacs_workers.PulseBlasterWorker
    n_flags = 12
    ts_flag = 11
    shot = (NovaTechClockTests.shot.replace('PulseBlasterUSB', 'PulseBlaster')
            .replace('pb_stop_programming/STOP', scheme)
            .replace('flag 21', 'flag 11').replace('flag 20', 'flag 10')
            .replace('flag 19', 'flag 9').replace("wait('pause', 1e-3)", ''))
