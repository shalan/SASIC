# The constraints the flow guide's timing figures use: a 20 ns clock, 2 ns of input and output delay.
create_clock -name clk -period 20 [get_ports clk]
set_input_delay 2 -clock clk [lsearch -all -inline -not -exact [all_inputs] [get_ports clk]]
set_output_delay 2 -clock clk [all_outputs]
