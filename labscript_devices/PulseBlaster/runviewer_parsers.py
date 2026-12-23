#####################################################################
#                                                                   #
# /labscript_devices/PulseBlaster/runviewer_parsers.py              #
#                                                                   #
# Copyright 2013, Monash University                                 #
#                                                                   #
# This file is part of the module labscript_devices, in the         #
# labscript suite (see http://labscriptsuite.org), and is           #
# licensed under the Simplified BSD License. See the license.txt    #
# file in the root of the project for the full license.             #
#                                                                   #
#####################################################################

import numpy as np
import labscript_utils.h5_lock, h5py
from labscript_devices.common.runviewer import PseudoclockParser

from .labscript_devices import PulseBlasterBase


class PulseBlasterBaseParser(PseudoclockParser):
    """Runviewer's traces of a PulseBlaster board's program and its flags. A board's
    class sets ``num_flags``."""

    def __init__(self, path, device):
        super().__init__(path, device)

        # Lookup tables of the strings used as dictionary keys, so that the methods
        # that add a row to the traces do not format them each time.
        self.flag_strings = {}
        self.flag_powers = {}

        for i in range(self.num_flags):
            self.flag_strings[i] = 'flag %d'%i
            self.flag_powers[i] = 2**i

    def _duration(self, row):
        # A LONG_DELAY runs its length as many times as its data says
        repeats = row['inst_data'] if row['inst'] == 7 else 1
        return repeats * row['length'] * 1.0e-9

    def get_traces(self, add_trace, clock=None):
        with h5py.File(self.path, 'r') as f:
            pulse_program = f['devices/%s/PULSE_PROGRAM'%self.name][:]

        times = []
        traces = self._new_traces()

        resume = self.resume_times(clock, PulseBlasterBase.trigger_delay)
        t = resume(0, 0.)
        waits = 0
        i = 0
        while i < len(pulse_program):
            # ignore the first 2 instructions, they are dummy instructions for BLACS
            if i < 2:
                i += 1
                continue

            row = pulse_program[i]

            if row['inst'] == 2: # LOOP
                loops = int(row['inst_data'])

                buffer = {}
                j = i
                while loops > 0:
                    looping = True
                    while looping:
                        row = pulse_program[j]
                        # Remember where each instruction of the loop first entered the
                        # traces, so that later passes copy those values
                        if j not in buffer:
                            times.append(t)
                            self._add_pulse_program_row_to_traces(traces, row)
                            buffer[j] = len(times)-1
                        else:
                            times.append(t)
                            self._add_pulse_program_row_from_buffer(traces, buffer[j])

                        t+= self._duration(row)

                        if row['inst'] == 3: # END_LOOP
                            looping = False
                            j = int(row['inst_data']) if loops > 1 else j
                        else:
                            j+=1
                    loops -= 1

                i = j

            else:
                if row['inst'] == 8: # WAIT
                    print('Wait at %.9f'%t)
                    pass
                times.append(t)
                self._add_pulse_program_row_to_traces(traces, row)
                t+= self._duration(row)

                if row['inst'] == 8: # WAIT
                    # It resumes where the wait began, not after the WAIT's delay.
                    waits += 1
                    t = resume(waits, times[-1])

            i += 1

        print('Stop time: %.9f'%t)
        to_return = {}
        times = np.array(times, dtype=np.float64)
        for name, data in traces.items():
            to_return[name] = (times, np.array(data))

        clocklines_and_triggers = {}
        for pseudoclock_name, pseudoclock in self.device.child_list.items():
            for clock_line_name, clock_line in pseudoclock.child_list.items():
                if clock_line.parent_port == 'internal':
                    parent_device_name = '%s.direct_outputs'%self.name
                    for internal_device_name, internal_device in clock_line.child_list.items():
                        for channel_name, channel in internal_device.child_list.items():
                            if channel.parent_port not in to_return:
                                self._add_output_traces(add_trace, channel, to_return, parent_device_name)
                                continue
                            # A flag that triggers devices, a Trigger of any class, clocks them
                            if channel.child_list:
                                clocklines_and_triggers[channel_name] = to_return[channel.parent_port]
                            add_trace(channel_name, to_return[channel.parent_port], parent_device_name, channel.parent_port)
                else:
                    trace = to_return[clock_line.parent_port]
                    add_trace(clock_line_name, trace, self.name, clock_line.parent_port)
                    # Show the pin voltage, but give child parsers a logical clock.
                    # The reserved rows of older programs have all flags low.
                    flag = int(clock_line.parent_port.split()[1])
                    if pulse_program[0]['flags'] & (1 << flag):
                        trace = (trace[0], 1 - trace[1])
                    clocklines_and_triggers[clock_line_name] = trace

        return clocklines_and_triggers

    def _new_traces(self):
        return {self.flag_strings[i]: [] for i in range(self.num_flags)}

    def _add_output_traces(self, add_trace, channel, to_return, parent_device_name):
        """Add the traces of a direct output that is not a flag; a board without such
        outputs has none."""

    def _add_pulse_program_row_from_buffer(self, traces, index):
        for i in range(self.num_flags):
            traces[self.flag_strings[i]].append(traces[self.flag_strings[i]][index])

    def _add_pulse_program_row_to_traces(self, traces, row):
        flags = np.binary_repr(row['flags'],self.num_flags)[::-1]
        for i in range(self.num_flags):
            traces[self.flag_strings[i]].append(int(flags[i]))


class DDSPulseBlasterParserMixin:
    """The parser's part for the two DDS outputs of a PulseBlaster board that has
    them. It comes before :class:`PulseBlasterBaseParser` in a board's bases."""

    num_dds = 2

    def __init__(self, path, device):
        super().__init__(path, device)
        # Lookup tables of the strings used as dictionary keys, as the flags' are.
        self.dds_strings = {}
        for i in range(self.num_dds):
            self.dds_strings[i] = {}
            self.dds_strings[i]['ddsfreq'] = 'dds %d_freq'%i
            self.dds_strings[i]['ddsamp'] = 'dds %d_amp'%i
            self.dds_strings[i]['ddsphase'] = 'dds %d_phase'%i
            self.dds_strings[i]['freq'] = 'freq%d'%i
            self.dds_strings[i]['amp'] = 'amp%d'%i
            self.dds_strings[i]['phase'] = 'phase%d'%i
            self.dds_strings[i]['dds_en'] = 'dds_en%d'%i

    def get_traces(self, add_trace, clock=None):
        with h5py.File(self.path, 'r') as f:
            self.dds_registers = {}
            for i in range(self.num_dds):
                self.dds_registers[i] = {}
                for reg in ['FREQ', 'AMP', 'PHASE']:
                    self.dds_registers[i][reg] = f['devices/%s/DDS%d/%s_REGS'%(self.name, i, reg)][:]
        return super().get_traces(add_trace, clock)

    def _new_traces(self):
        traces = super()._new_traces()
        for i in range(self.num_dds):
            for sub_chnl in ['freq', 'amp', 'phase']:
                traces['dds %d_%s'%(i,sub_chnl)] = []
        return traces

    def _add_output_traces(self, add_trace, channel, to_return, parent_device_name):
        # A DDS of any class has a trace for each of its sub-channels
        for subchnl_name, subchnl in channel.child_list.items():
            connection = '%s_%s'%(channel.parent_port, subchnl.parent_port)
            if connection in to_return:
                add_trace(subchnl.name, to_return[connection], parent_device_name, connection)

    def _add_pulse_program_row_from_buffer(self, traces, index):
        super()._add_pulse_program_row_from_buffer(traces, index)
        for i in range(self.num_dds):
            current_strings = self.dds_strings[i]
            traces[current_strings['ddsfreq']].append(traces[current_strings['ddsfreq']][index])
            traces[current_strings['ddsphase']].append(traces[current_strings['ddsphase']][index])
            traces[current_strings['ddsamp']].append(traces[current_strings['ddsamp']][index])

    def _add_pulse_program_row_to_traces(self, traces, row):
        super()._add_pulse_program_row_to_traces(traces, row)
        # The keys for the traces dictionary and the row array come from self.dds_strings
        for i in range(self.num_dds):
            current_strings = self.dds_strings[i]
            current_dds = self.dds_registers[i]

            traces[current_strings['ddsfreq']].append(current_dds['FREQ'][row[current_strings['freq']]])
            traces[current_strings['ddsphase']].append(current_dds['PHASE'][row[current_strings['phase']]])
            amp = current_dds['AMP'][row[current_strings['amp']]] if row[current_strings['dds_en']] else 0
            traces[current_strings['ddsamp']].append(amp)


class PulseBlasterParser(DDSPulseBlasterParserMixin, PulseBlasterBaseParser):
    num_flags = 12
