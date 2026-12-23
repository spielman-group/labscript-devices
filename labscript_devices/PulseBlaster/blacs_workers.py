#####################################################################
#                                                                   #
# /labscript_devices/PulseBlaster/blacs_workers.py                  #
#                                                                   #
# Copyright 2013, Monash University                                 #
#                                                                   #
# This file is part of the module labscript_devices, in the         #
# labscript suite (see http://labscriptsuite.org), and is           #
# licensed under the Simplified BSD License. See the license.txt    #
# file in the root of the project for the full license.             #
#                                                                   #
#####################################################################

import warnings

from labscript_devices.common.pseudoclock import PseudoclockWorker


class PulseBlasterBaseWorker(PseudoclockWorker):
    """The worker of a PulseBlaster board's pseudoclock and flags. A board's class
    sets ``clock_frequency``, in Hz."""

    # LEGACY CORE_CLOCK_FREQ COMPATIBILITY. DEPRECATED CODE, WILL BE REMOVED.
    # A board's subclass may set core_clock_freq, in MHz, as upstream documents, and
    # a workerarg overrides it.
    core_clock_freq = None

    def init(self):
        exec('from spinapi import *', globals())
        global h5py; import labscript_utils.h5_lock, h5py
        global zprocess; import zprocess

        self.pb_start = pb_start
        self.pb_stop = pb_stop
        self.pb_reset = pb_reset
        self.pb_close = pb_close
        self.pb_read_status = pb_read_status
        self.smart_cache = {'pulse_program':None,'ready_to_go':False,
                            'initial_values':None}

        # Posted by the wait monitor when all waits (if any) have completed, so that
        # we can tell the difference between a wait and the end of an experiment.
        self.all_waits_finished = zprocess.Event('all_waits_finished')
        self.waits_pending = False

        pb_select_board(self.board_number)
        pb_init()
        # LEGACY CORE_CLOCK_FREQ COMPATIBILITY. DEPRECATED CODE, WILL BE REMOVED.
        if self.core_clock_freq is not None:
            warnings.warn(
                f"{type(self).__name__}.core_clock_freq, in MHz, will be removed; "
                "set clock_frequency, in Hz.", FutureWarning
            )
            self.clock_frequency = self.core_clock_freq * 1e6
        pb_core_clock(self.clock_frequency / 1e6)

        # Only a buffered shot sets these, so they are off or None in manual mode.
        self.time_based_stop_workaround = False
        self.time_based_shot_duration = None
        self.time_based_shot_end_time = None

    def program_manual(self,front_panel_values):
        # SpinAPI takes flags as a string with flag 0 first, like '101100011111', or as
        # an integer with flag 0 the lowest bit, so the same flags are 0b111110001101:
        # the two read in opposite directions.
        flags = ''
        for i in range(self.n_flags):
            if front_panel_values['flag %d'%i]:
                flags += '1'
            else:
                flags += '0'

        if self.programming_scheme == 'pb_stop_programming/STOP':
            # Need to ensure device is stopped before programming - or we won't know what line it's on.
            pb_stop()

        # Write the first two lines of the pulse program:
        pb_start_programming(PULSE_PROGRAM)
        # Line zero is a wait:
        pb_inst_pbonly(flags, WAIT, 0, 100)
        # Line one is a branch to line 0:
        pb_inst_pbonly(flags, BRANCH, 0, 100)
        pb_stop_programming()

        # Now we're waiting on line zero, so when we start() we'll go to
        # line one, then branch back to zero, completing the static update:
        pb_start()

        # The pulse program now has a branch in line one, and so can't proceed to the pulse program
        # without a reprogramming of the first two lines:
        self.smart_cache['ready_to_go'] = False

        return {}

    def start_run(self):
        if self.programming_scheme == 'pb_start/BRANCH':
            pb_start()
        elif self.programming_scheme == 'pb_stop_programming/STOP':
            pb_stop_programming()
            pb_start()
        else:
            raise ValueError(
                f"Invalid programming_scheme {self.programming_scheme!r}: use "
                "'pb_start/BRANCH' or 'pb_stop_programming/STOP'."
            )
        if self.time_based_stop_workaround:
            import time
            self.time_based_shot_end_time = time.time() + self.time_based_shot_duration

    def transition_to_buffered(self,device_name,h5_file,front_panel_values,fresh):
        self.h5_file = h5_file
        if self.programming_scheme == 'pb_stop_programming/STOP':
            # Need to ensure device is stopped before programming - or we wont know what line it's on.
            pb_stop()
        with h5py.File(h5_file,'r') as hdf5_file:
            group = hdf5_file['devices/%s'%device_name]

            # Is this shot using the fixed-duration workaround instead of checking the PulseBlaster's status?
            self.time_based_stop_workaround = group.attrs.get('time_based_stop_workaround', False)
            if self.time_based_stop_workaround:
                self.time_based_shot_duration = (group.attrs['stop_time']
                                                 + hdf5_file['waits'][:]['timeout'].sum()
                                                 + group.attrs['time_based_stop_workaround_extra_time'])

            # Include the reserved rows in the cache comparison. Their flags
            # hold the clocks that must idle high before the first tick.
            pulse_program = group['PULSE_PROGRAM'][:]
            idle_high = pulse_program[0]['flags']

            # The final state of the PulseBlaster. z's are the args we don't need:
            flags,z,z,z = pulse_program[-1]

            if fresh or (self.smart_cache['initial_values'] != front_panel_values) or \
                (len(self.smart_cache['pulse_program']) != len(pulse_program)) or \
                (self.smart_cache['pulse_program'] != pulse_program).any() or \
                not self.smart_cache['ready_to_go']:
                pb_start_programming(PULSE_PROGRAM)

                self.smart_cache['ready_to_go'] = True
                self.smart_cache['initial_values'] = front_panel_values

                # Flags as a string, flag 0 first, as in program_manual.
                initial_flags = ''
                for i in range(self.n_flags):
                    if idle_high & (1 << i) or front_panel_values['flag %d'%i]:
                        initial_flags += '1'
                    else:
                        initial_flags += '0'

                if self.programming_scheme == 'pb_start/BRANCH':
                    # Line zero is a wait on the final state of the program in 'pb_start/BRANCH' mode
                    pb_inst_pbonly(flags,WAIT,0,100)
                else:
                    # Line zero otherwise just contains the initial flags
                    pb_inst_pbonly(initial_flags,CONTINUE,0,100)

                # Line one is a continue with the current front panel values:
                pb_inst_pbonly(initial_flags, CONTINUE, 0, 100)
                if fresh or len(self.smart_cache['pulse_program']) != len(pulse_program) or \
                (self.smart_cache['pulse_program'] != pulse_program).any():
                    self.smart_cache['pulse_program'] = pulse_program
                    for args in pulse_program[2:]:
                        pb_inst_pbonly(*args)

                if self.programming_scheme == 'pb_start/BRANCH':
                    # We will be triggered by pb_start() if we are the master pseudoclock, or by
                    # a single hardware trigger from the master if we are not:
                    pb_stop_programming()
                elif self.programming_scheme == 'pb_stop_programming/STOP':
                    # Stay in programming mode: the PulseBlaster must not respond to hardware
                    # triggers (such as a 50/60 Hz line trigger) until start_run calls
                    # pb_stop_programming() when we are ready.
                    pass
                else:
                    raise ValueError(
                        f"Invalid programming_scheme {self.programming_scheme!r}: use "
                        "'pb_start/BRANCH' or 'pb_stop_programming/STOP'."
                    )

            elif self.programming_scheme == 'pb_stop_programming/STOP':
                # Start programming even if smart programming skipped it, so that we are
                # ready to be triggered by start_run's call to pb_stop_programming():
                pb_start_programming(PULSE_PROGRAM)

            # Are there waits in use in this experiment? The monitor waiting for the end
            # of the experiment will need to know:
            wait_monitor_exists = bool(hdf5_file['waits'].attrs['wait_monitor_acquisition_device'])
            waits_in_use = bool(len(hdf5_file['waits']))
            self.waits_pending = wait_monitor_exists and waits_in_use
            if waits_in_use and not wait_monitor_exists:
                # Compiling should have caught this. Without a wait monitor we can't tell
                # when the shot is over, unless it ends in a STOP instruction:
                assert self.programming_scheme == 'pb_stop_programming/STOP'

            return_values = {}
            # The integer's lowest bit is flag 0, so its binary string is reversed:
            return_flags = str(bin(flags)[2:]).rjust(self.n_flags,'0')[::-1]
            for i in range(self.n_flags):
                return_values['flag %d'%i] = return_flags[i]

            return return_values

    def check_status(self):
        if self.waits_pending:
            try:
                self.all_waits_finished.wait(self.h5_file, timeout=0)
                self.waits_pending = False
            except zprocess.TimeoutError:
                pass
        if self.time_based_shot_end_time is not None:
            import time
            time_based_shot_over = time.time() > self.time_based_shot_end_time
        else:
            time_based_shot_over = None
        return pb_read_status(), self.waits_pending, time_based_shot_over

    def shot_finished(self):
        status, waits_pending, time_based_shot_over = self.check_status()

        if self.programming_scheme == 'pb_start/BRANCH':
            done_condition = status['waiting']
        elif self.programming_scheme == 'pb_stop_programming/STOP':
            done_condition = status['stopped']

        if time_based_shot_over is not None:
            done_condition = time_based_shot_over
        return done_condition and not waits_pending

    def transition_to_manual(self):
        self.wait_for_end_of_shot()
        # Back to the manual-mode values that init sets:
        self.time_based_stop_workaround = False
        self.time_based_shot_duration = None
        self.time_based_shot_end_time = None

        return True

    def abort(self):
        self.pb_stop()
        self.pb_reset()

        # abort_buffered in the GUI process queues up a program_device state, which will
        # reprogram the device and call pb_start(). This ensures the device isn't
        # accidentally retriggered by another device while it runs this abort function.
        return True

    def abort_buffered(self):
        return self.abort()

    def abort_transition_to_buffered(self):
        # Nothing to undo here: blacs reprograms the board after a transition abort
        return True

    def shutdown(self):
        pass


class DDSPulseBlasterWorkerMixin:
    """The worker's part for the two DDS outputs of a PulseBlaster board that has
    them. It comes before :class:`PulseBlasterBaseWorker` in a board's bases."""

    def init(self):
        super().init()
        self.smart_cache.update({'amps0':None,'freqs0':None,'phases0':None,
                                 'amps1':None,'freqs1':None,'phases1':None})

    def program_manual(self,front_panel_values):

        if self.programming_scheme == 'pb_stop_programming/STOP':
            # Need to ensure device is stopped before programming - or we won't know what line it's on.
            pb_stop()

        for i in range(2):
            pb_select_dds(i)
            # Program the frequency, amplitude and phase into their
            # zeroth registers:
            program_amp_regs(front_panel_values['dds %d'%i]['amp']) # Does not call pb_stop_programming anyway, so no kwarg needed
            program_freq_regs(front_panel_values['dds %d'%i]['freq']/10.0**6, call_stop_programming=False) # method expects MHz
            program_phase_regs(front_panel_values['dds %d'%i]['phase'], call_stop_programming=False)

        # Flags as a string, flag 0 first, as in PulseBlasterBaseWorker.program_manual.
        flags = ''
        for i in range(self.n_flags):
            if front_panel_values['flag %d'%i]:
                flags += '1'
            else:
                flags += '0'

        # Write the first two lines of the pulse program:
        pb_start_programming(PULSE_PROGRAM)
        # Line zero is a wait:
        pb_inst_dds2(0,0,0,front_panel_values['dds 0']['gate'],0,0,0,0,front_panel_values['dds 1']['gate'],0,flags, WAIT, 0, 100)
        # Line one is a branch to line 0:
        pb_inst_dds2(0,0,0,front_panel_values['dds 0']['gate'],0,0,0,0,front_panel_values['dds 1']['gate'],0,flags, BRANCH, 0, 100)
        pb_stop_programming()

        # Now we're waiting on line zero, so when we start() we'll go to
        # line one, then branch back to zero, completing the static update:
        pb_start()

        # The pulse program now has a branch in line one, and so can't proceed to the pulse program
        # without a reprogramming of the first two lines:
        self.smart_cache['ready_to_go'] = False

        return {}

    def transition_to_buffered(self,device_name,h5_file,front_panel_values,fresh):
        self.h5_file = h5_file
        if self.programming_scheme == 'pb_stop_programming/STOP':
            # Need to ensure device is stopped before programming - or we wont know what line it's on.
            pb_stop()
        with h5py.File(h5_file,'r') as hdf5_file:
            group = hdf5_file['devices/%s'%device_name]

            # Is this shot using the fixed-duration workaround instead of checking the PulseBlaster's status?
            self.time_based_stop_workaround = group.attrs.get('time_based_stop_workaround', False)
            if self.time_based_stop_workaround:
                self.time_based_shot_duration = (group.attrs['stop_time']
                                                 + hdf5_file['waits'][:]['timeout'].sum()
                                                 + group.attrs['time_based_stop_workaround_extra_time'])

            ampregs = []
            freqregs = []
            phaseregs = []
            for i in range(2):
                amps = group['DDS%d/AMP_REGS'%i][:]
                freqs = group['DDS%d/FREQ_REGS'%i][:]
                phases = group['DDS%d/PHASE_REGS'%i][:]

                amps[0] = front_panel_values['dds %d'%i]['amp']
                freqs[0] = front_panel_values['dds %d'%i]['freq']/10.0**6 # registers are in MHz, the front panel in Hz
                phases[0] = front_panel_values['dds %d'%i]['phase']

                pb_select_dds(i)
                # Only reprogram each thing if there's been a change:
                if fresh or len(amps) != len(self.smart_cache['amps%d'%i]) or (amps != self.smart_cache['amps%d'%i]).any():
                    self.smart_cache['amps%d'%i] = amps
                    program_amp_regs(*amps)
                if fresh or len(freqs) != len(self.smart_cache['freqs%d'%i]) or (freqs != self.smart_cache['freqs%d'%i]).any():
                    self.smart_cache['freqs%d'%i] = freqs
                    # We must not call stop_programming() until the end, lest the PulseBlaster
                    # become responsive to triggers before we are done programming. That is an
                    # issue only for the frequency and phase registers, not program_amp_regs.
                    program_freq_regs(*freqs, call_stop_programming=False)
                if fresh or len(phases) != len(self.smart_cache['phases%d'%i]) or (phases != self.smart_cache['phases%d'%i]).any():
                    self.smart_cache['phases%d'%i] = phases
                    # As for the frequencies, no pb_stop_programming here:
                    program_phase_regs(*phases, call_stop_programming=False)

                ampregs.append(amps)
                freqregs.append(freqs)
                phaseregs.append(phases)

            # Include the reserved rows in the cache comparison. Their flags
            # hold the clocks that must idle high before the first tick.
            pulse_program = group['PULSE_PROGRAM'][:]
            idle_high = pulse_program[0]['flags']

            # The final state of the PulseBlaster. z's are the args we don't need:
            freqreg0,phasereg0,ampreg0,en0,z,freqreg1,phasereg1,ampreg1,en1,z,flags,z,z,z = pulse_program[-1]
            finalfreq0 = freqregs[0][freqreg0]*10.0**6 # Front panel expects frequency in Hz
            finalfreq1 = freqregs[1][freqreg1]*10.0**6 # Front panel expects frequency in Hz
            finalamp0 = ampregs[0][ampreg0]
            finalamp1 = ampregs[1][ampreg1]
            finalphase0 = phaseregs[0][phasereg0]
            finalphase1 = phaseregs[1][phasereg1]

            # Always start programming, even if smart programming skips the rest, so that
            # we are ready to be triggered by a call to pb_stop_programming(), here or in
            # start_run.
            pb_start_programming(PULSE_PROGRAM)

            if fresh or (self.smart_cache['initial_values'] != front_panel_values) or \
                (len(self.smart_cache['pulse_program']) != len(pulse_program)) or \
                (self.smart_cache['pulse_program'] != pulse_program).any() or \
                not self.smart_cache['ready_to_go']:

                self.smart_cache['ready_to_go'] = True
                self.smart_cache['initial_values'] = front_panel_values

                # Flags as a string, flag 0 first, as in PulseBlasterBaseWorker.program_manual.
                initial_flags = ''
                for i in range(self.n_flags):
                    if idle_high & (1 << i) or front_panel_values['flag %d'%i]:
                        initial_flags += '1'
                    else:
                        initial_flags += '0'

                if self.programming_scheme == 'pb_start/BRANCH':
                    # Line zero is a wait on the final state of the program in 'pb_start/BRANCH' mode
                    pb_inst_dds2(freqreg0,phasereg0,ampreg0,en0,0,freqreg1,phasereg1,ampreg1,en1,0,flags,WAIT,0,100)
                else:
                    # Line zero otherwise just contains the initial state
                    pb_inst_dds2(0,0,0,front_panel_values['dds 0']['gate'],0,0,0,0,front_panel_values['dds 1']['gate'],0,initial_flags, CONTINUE, 0, 100)

                # Line one is a continue with the current front panel values:
                pb_inst_dds2(0,0,0,front_panel_values['dds 0']['gate'],0,0,0,0,front_panel_values['dds 1']['gate'],0,initial_flags, CONTINUE, 0, 100)
                if fresh or len(self.smart_cache['pulse_program']) != len(pulse_program) or \
                (self.smart_cache['pulse_program'] != pulse_program).any():
                    self.smart_cache['pulse_program'] = pulse_program
                    for args in pulse_program[2:]:
                        pb_inst_dds2(*args)

            if self.programming_scheme == 'pb_start/BRANCH':
                # We will be triggered by pb_start() if we are the master pseudoclock, or by
                # a single hardware trigger from the master if we are not:
                pb_stop_programming()
            elif self.programming_scheme == 'pb_stop_programming/STOP':
                # Stay in programming mode: the PulseBlaster must not respond to hardware
                # triggers (such as a 50/60 Hz line trigger) until start_run calls
                # pb_stop_programming() when we are ready.
                pass
            else:
                raise ValueError(
                    f"Invalid programming_scheme {self.programming_scheme!r}: use "
                    "'pb_start/BRANCH' or 'pb_stop_programming/STOP'."
                )

            # Are there waits in use in this experiment? The monitor waiting for the end
            # of the experiment will need to know:
            wait_monitor_exists = bool(hdf5_file['waits'].attrs['wait_monitor_acquisition_device'])
            waits_in_use = bool(len(hdf5_file['waits']))
            self.waits_pending = wait_monitor_exists and waits_in_use
            if waits_in_use and not wait_monitor_exists:
                # Compiling should have caught this. Without a wait monitor we can't tell
                # when the shot is over, unless it ends in a STOP instruction:
                assert self.programming_scheme == 'pb_stop_programming/STOP'

            return_values = {'dds 0':{'freq':finalfreq0, 'amp':finalamp0, 'phase':finalphase0, 'gate':en0},
                             'dds 1':{'freq':finalfreq1, 'amp':finalamp1, 'phase':finalphase1, 'gate':en1},
                            }
            # The integer's lowest bit is flag 0, so its binary string is reversed:
            return_flags = str(bin(flags)[2:]).rjust(self.n_flags,'0')[::-1]
            for i in range(self.n_flags):
                return_values['flag %d'%i] = return_flags[i]

            return return_values


class PulseBlasterWorker(DDSPulseBlasterWorkerMixin, PulseBlasterBaseWorker):
    clock_frequency = 75e6
