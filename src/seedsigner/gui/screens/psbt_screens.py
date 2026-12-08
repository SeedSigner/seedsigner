import math
import time

from dataclasses import dataclass
from gettext import gettext as _
from gettext import ngettext
from PIL import Image, ImageDraw, ImageFilter

from seedsigner.gui.components import (BtcAmount, Icon, FontAwesomeIconConstants, IconTextLine, FormattedAddress, GUIConstants, Fonts, SeedSignerIconConstants, TextArea,
    calc_bezier_curve, linear_interp)
from seedsigner.gui.renderer import Renderer
from seedsigner.models.threads import BaseThread

from .screen import ButtonListScreen, ButtonOption


@dataclass
class PSBTReviewScreen(ButtonListScreen):
    lines: tuple[str, ...] = ()
    detail: str = ""

    def __post_init__(self):
        self.is_bottom_list = True
        super().__post_init__()

        y = self.top_nav.height + GUIConstants.COMPONENT_PADDING
        for line in self.lines:
            component = TextArea(text=line, screen_y=y, font_size=GUIConstants.LABEL_FONT_SIZE)
            self.components.append(component)
            y += component.height + GUIConstants.BODY_LINE_SPACING

        if self.detail:
            self.components.append(TextArea(
                text=self.detail,
                screen_y=y + GUIConstants.COMPONENT_PADDING,
                font_name=GUIConstants.FIXED_WIDTH_FONT_NAME,
                font_size=GUIConstants.LABEL_FONT_SIZE,
            ))



@dataclass
class PSBTOverviewScreen(ButtonListScreen):
    spend_amount: int = 0
    change_amount: int = 0
    fee_amount: int = 0
    num_inputs: int = 0
    num_self_transfer_outputs: int = 0
    num_change_outputs: int = 0
    destination_addresses: list[str] = None
    op_return_amounts: list[int] = None
    is_high_fee_tx: bool = False

    # Appended to a row that needs the user's attention, drawn in the dire warning color
    WARNING_MARK = " (!)"
    


    def __post_init__(self):
        # Customize defaults
        self.title = _("Review Transaction")
        self.is_bottom_list = True
        self.button_data = [ButtonOption("Review details")]

        super().__post_init__()

        # Prep the headline amount being spent in large callout
        # icon_text_lines_y = self.components[-1].screen_y + self.components[-1].height
        icon_text_lines_y = self.top_nav.height + GUIConstants.COMPONENT_PADDING

        if not self.destination_addresses:
            # This is a self-transfer
            spend_amount = self.change_amount
        else:
            spend_amount = self.spend_amount

        self.components.append(BtcAmount(
            total_sats=spend_amount,
            screen_y=icon_text_lines_y,
        ))

        # Prep the transaction flow chart
        self.chart_x = 0
        self.chart_y = self.components[-1].screen_y + self.components[-1].height + int(GUIConstants.COMPONENT_PADDING/2)
        chart_height = self.buttons[0].screen_y - self.chart_y - GUIConstants.COMPONENT_PADDING

        # We need to supersample the whole panel so that small/thin elements render
        # clearly.
        ssf = 4  # super-sampling factor

        # Set up our temp supersampled rendering surface
        image = Image.new(
            "RGB",
            (self.canvas_width * ssf, chart_height * ssf),
            GUIConstants.BACKGROUND_COLOR
        )
        draw = ImageDraw.Draw(image)

        font_size = GUIConstants.BODY_FONT_MIN_SIZE * ssf
        font = Fonts.get_font(GUIConstants.get_body_font_name(), font_size)

        (left, top, right, bottom) = font.getbbox(text="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890[]", anchor="lt")
        chart_text_height = bottom
        vertical_center = int(image.height/2)
        # Supersampling renders thin elements poorly if they land on an even line before scaling down
        if vertical_center % 2 == 1:
            vertical_center += 1

        association_line_color = "#666"
        association_line_width = 3*ssf
        curve_steps = 4
        chart_font_color = "#ddd"
        
        # First calculate how wide the inputs col will be
        inputs_column = []
        if self.num_inputs == 1:
            inputs_column.append(_("1 input"))
        elif self.num_inputs > 5:
            inputs_column.append(_("input 1"))
            inputs_column.append(_("input 2"))
            # TRANSLATOR_NOTE: Indicates that items have been omitted from a series: e.g. "1, 2, 3, [...], 8"
            inputs_column.append(_("[ ... ]"))
            # TRANSLATOR_NOTE: Input number will be inserted (e.g. "input 3")
            inputs_column.append(_("input {}").format(self.num_inputs-1))
            inputs_column.append(_("input {}").format(self.num_inputs))
        else:
            for i in range(0, self.num_inputs):
                inputs_column.append(_("input {}").format(i+1))

        max_inputs_text_width = 0
        for input in inputs_column:
            left, top, right, bottom  = font.getbbox(input)
            tw, th = right - left, bottom - top
            max_inputs_text_width = max(tw, max_inputs_text_width)

        # Given how wide we want our curves on each side to be...
        curve_width = 4*GUIConstants.COMPONENT_PADDING*ssf

        # ...and the minimum center divider width...
        center_bar_width = 2*GUIConstants.COMPONENT_PADDING*ssf

        # We can calculate how wide the destination col can be
        max_destination_col_width = image.width - (GUIConstants.EDGE_PADDING*ssf + max_inputs_text_width + \
            int(GUIConstants.COMPONENT_PADDING*ssf/4) + curve_width + \
                center_bar_width + \
                    curve_width + int(GUIConstants.COMPONENT_PADDING*ssf/4) + \
                        GUIConstants.EDGE_PADDING*ssf)
        
        # if self.num_inputs == 1:
        #     # Use up more of the space on the input side
        #     max_destination_col_width += curve_width
        
        # Now let's maximize the actual destination col by adjusting our addr truncation
        def calculate_destination_col_width(truncate_at: int = 0):
            def truncate_destination_addr(addr):
                # TRANSLATOR_NOTE: Ellipsis ("...") characters used to truncate an address (e.g. "bc1qabc...")
                if len(addr) <= truncate_at + len(_("...")):
                    # No point in truncating
                    return addr

                return addr[:truncate_at] + _("...")
            
            destination_column = []

            if len(self.destination_addresses) + self.num_self_transfer_outputs <= 3:
                for addr in self.destination_addresses:
                    destination_column.append(truncate_destination_addr(addr))

                for i in range(0, self.num_self_transfer_outputs):
                    destination_column.append(truncate_destination_addr(_("self-transfer")))
            else:
                # destination_column.append(f"{len(self.destination_addresses)} recipients")
                destination_column.append(_("recipient 1"))
                # TRANSLATOR_NOTE: Indicates that items have been omitted from a series: e.g. "1, 2, 3, [...], 8"
                destination_column.append(_("[ ... ]"))
                # TRANSLATOR_NOTE: Inserts the recipient number (e.g. the fifth one is: "recipient 5")
                destination_column.append(_("recipient {}").format(len(self.destination_addresses) + self.num_self_transfer_outputs))

            fee_label = _("fee")
            if self.is_high_fee_tx:
                # Part of the label, not something appended at render time: the column is
                # measured from these strings, so a mark added later would be drawn
                # outside the width that was reserved for the row.
                fee_label += PSBTOverviewScreen.WARNING_MARK
            destination_column.append(fee_label)

            if self.op_return_amounts:
                # A single row covers all the OP_RETURN outputs, to save vertical space
                # TRANSLATOR_NOTE: Technical term, should probably NOT be translated in most languages
                op_return_label = _("OP_RETURN")
                for amount in self.op_return_amounts:
                    if amount > 0:
                        op_return_label += PSBTOverviewScreen.WARNING_MARK
                        break
                destination_column.append(op_return_label)

            if self.num_change_outputs > 0:
                for i in range(0, self.num_change_outputs):
                    # TRANSLATOR_NOTE: Label for a change output in the PSBT Overview flow diagram
                    destination_column.append(_("change"))

            max_destination_text_width = 0
            for destination in destination_column:
                left, top, right, bottom  = font.getbbox(destination)
                tw, th = right - left, bottom - top
                max_destination_text_width = max(tw, max_destination_text_width)
            
            return (max_destination_text_width, destination_column)
        
        if len(self.destination_addresses) + self.num_self_transfer_outputs > 3:
            # We're not going to display any destination addrs so truncation doesn't matter
            (destination_text_width, destination_column) = calculate_destination_col_width()
        else:
            destination_text_width = None
            destination_column = None
            # The fixed labels (fee, OP_RETURN, change) set the column's minimum width, so
            # we first measure the widest one. Setting truncate_at=0 cuts every address
            # down to just "...", which is narrower than any fixed label.
            (fixed_labels_width, _unused) = calculate_destination_col_width(truncate_at=0)

            # Steadily widen out the destination column until we run out of space. The
            # addresses can always widen to match the widest fixed label.
            width_limit = max(max_destination_col_width, fixed_labels_width)
            for i in range(6, 14):
                (new_width, new_col_text) = calculate_destination_col_width(truncate_at=i)
                if new_width > width_limit:
                    if not destination_text_width:
                        destination_text_width = new_width
                    if not destination_column:
                        destination_column = new_col_text
                    break
                destination_text_width = new_width
                destination_column = new_col_text

        destination_col_x = image.width - (destination_text_width + GUIConstants.EDGE_PADDING*ssf)

        # Now we can finalize our center bar values
        center_bar_x = GUIConstants.EDGE_PADDING*ssf + max_inputs_text_width + int(GUIConstants.COMPONENT_PADDING*ssf/4) + curve_width

        # Center bar stretches to fill any excess width
        center_bar_width = destination_col_x - int(GUIConstants.COMPONENT_PADDING*ssf/4) - curve_width - center_bar_x 

        # Position each input row
        num_rendered_inputs = len(inputs_column)
        if self.num_inputs == 1:
            inputs_y = vertical_center - int(chart_text_height/2)
            inputs_y_spacing = 0  # Not used
        else:
            inputs_y = int((image.height - num_rendered_inputs*chart_text_height) / (num_rendered_inputs + 1))
            inputs_y_spacing = inputs_y + chart_text_height

        # Don't render lines from an odd number
        if inputs_y % 2 == 1:
            inputs_y += 1
        if inputs_y_spacing % 2 == 1:
            inputs_y_spacing += 1

        inputs_conjunction_x = center_bar_x
        inputs_x = GUIConstants.EDGE_PADDING*ssf

        input_curves = []
        for input in inputs_column:
            # Calculate right-justified input display
            left, top, right, bottom  = font.getbbox(input)
            tw, th = right - left, bottom - top
            cur_x = inputs_x + max_inputs_text_width - tw
            draw.text(
                (cur_x, inputs_y),
                text=input,
                font=font,
                fill=chart_font_color,
                anchor="lt",
            )

            # Render the association line to the conjunction point
            # First calculate a bezier curve to an inflection point
            start_pt = (
                inputs_x + max_inputs_text_width + int(GUIConstants.COMPONENT_PADDING*ssf/4),
                inputs_y + int(chart_text_height/2)
            )
            conjunction_pt = (inputs_conjunction_x, vertical_center)
            mid_pt = (
                int(start_pt[0]*0.5 + conjunction_pt[0]*0.5), 
                int(start_pt[1]*0.5 + conjunction_pt[1]*0.5)
            )

            if len(inputs_column) == 1:
                # Use fewer segments for single input straight line
                bezier_points = [
                    start_pt,
                    linear_interp(start_pt, conjunction_pt, 0.33),
                    linear_interp(start_pt, conjunction_pt, 0.66),
                    conjunction_pt
                ]
            else:
                bezier_points = calc_bezier_curve(
                    start_pt,
                    (mid_pt[0], start_pt[1]),
                    mid_pt,
                    curve_steps
                )
                # We don't need the "final" point as it's repeated below
                bezier_points.pop()

                # Now render the second half after the inflection point
                bezier_points += calc_bezier_curve(
                    mid_pt,
                    (mid_pt[0], conjunction_pt[1]),
                    conjunction_pt,
                    curve_steps
                )

            input_curves.append(bezier_points)

            prev_pt = bezier_points[0]
            for pt in bezier_points[1:]:
                draw.line(
                    (prev_pt[0], prev_pt[1], pt[0], pt[1]),
                    fill=association_line_color,
                    width=association_line_width + 1,
                    joint="curve",
                )
                prev_pt = pt

            inputs_y += inputs_y_spacing
        
        # Render center bar
        draw.line(
            (
                center_bar_x,
                vertical_center,
                center_bar_x + center_bar_width,
                vertical_center
            ),
            fill=association_line_color,
            width=association_line_width
        )

        # Position each destination
        num_rendered_destinations = len(destination_column)
        if num_rendered_destinations == 1:
            destination_y = vertical_center - int(chart_text_height/2)
            destination_y_spacing = 0
        else:
            destination_y = int((image.height - num_rendered_destinations*chart_text_height) / (num_rendered_destinations + 1))
            destination_y_spacing = destination_y + chart_text_height

        # Don't render lines from an odd number
        if destination_y % 2 == 1:
            destination_y += 1
        if destination_y_spacing % 2 == 1:
            destination_y_spacing += 1

        destination_conjunction_x = center_bar_x + center_bar_width
        recipients_text_x = destination_col_x

        output_curves = []
        for destination in destination_column:
            text_color = chart_font_color
            if destination.endswith(PSBTOverviewScreen.WARNING_MARK):
                text_color = GUIConstants.DIRE_WARNING_COLOR

            draw.text(
                (recipients_text_x, destination_y),
                text=destination,
                font=font,
                fill=text_color,
                anchor="lt"
            )

            # Render the association line from the conjunction point
            # First calculate a bezier curve to an inflection point
            conjunction_pt = (destination_conjunction_x, vertical_center)
            end_pt = (
                conjunction_pt[0] + curve_width,
                destination_y + int(chart_text_height/2)
            )
            mid_pt = (
                int(conjunction_pt[0]*0.5 + end_pt[0]*0.5), 
                int(conjunction_pt[1]*0.5 + end_pt[1]*0.5)
            )

            bezier_points = calc_bezier_curve(
                conjunction_pt,
                (mid_pt[0], conjunction_pt[1]),
                mid_pt,
                curve_steps
            )
            # We don't need the "final" point as it's repeated below
            bezier_points.pop()

            # Now render the second half after the inflection point
            curve_bias = 1.0
            bezier_points += calc_bezier_curve(
                mid_pt,
                (int(mid_pt[0]*curve_bias + end_pt[0]*(1.0-curve_bias)), end_pt[1]),
                end_pt,
                curve_steps
            )

            output_curves.append(bezier_points)

            prev_pt = bezier_points[0]
            for pt in bezier_points[1:]:
                draw.line(
                    (prev_pt[0], prev_pt[1], pt[0], pt[1]),
                    fill=association_line_color,
                    width=association_line_width + 1,
                    joint="curve",
                )
                prev_pt = pt

            destination_y += destination_y_spacing

        # Resize to target and sharpen final image
        image = image.resize((self.canvas_width, chart_height), Image.Resampling.LANCZOS)
        self.paste_images.append((image.filter(ImageFilter.SHARPEN), (self.chart_x, self.chart_y)))

        # Pass input and output curves to the animation thread
        self.threads.append(
            PSBTOverviewScreen.TxExplorerAnimationThread(
                inputs=input_curves,
                outputs=output_curves,
                supersampling_factor=ssf,
                offset_y=self.chart_y,
                renderer=self.renderer
            )
        )



    class TxExplorerAnimationThread(BaseThread):
        def __init__(self, inputs, outputs, supersampling_factor, offset_y, renderer: Renderer):
            super().__init__()

            # Translate the point coords into renderer space
            ssf = supersampling_factor
            self.inputs = [[(int(i[0]/ssf), int(i[1]/ssf + offset_y)) for i in curve] for curve in inputs]
            self.outputs = [[(int(i[0]/ssf), int(i[1]/ssf + offset_y)) for i in curve] for curve in outputs]
            self.renderer = renderer


        def run(self):
            pulse_color = GUIConstants.ACCENT_COLOR
            reset_color = "#666"
            line_width = 3

            pulses = []

            # The center bar needs to be segmented to support animation across it
            start_pt = self.inputs[0][-1]
            end_pt = self.outputs[0][0]
            if start_pt == end_pt:
                # In single input the center bar width can be zeroed out.
                # Ugly hack: Insert this line segment that will be skipped otherwise.
                center_bar_pts = [end_pt, self.outputs[0][1]]
            else:
                center_bar_pts = [
                    start_pt,
                    linear_interp(start_pt, end_pt, 0.25),
                    linear_interp(start_pt, end_pt, 0.50),
                    linear_interp(start_pt, end_pt, 0.75),
                    end_pt,
                ]

            def draw_line_segment(curves, i, j, color):
                # print(f"draw: {curves[0][i]} to {curves[0][j]}")
                for points in curves:
                    pt1 = points[i]
                    pt2 = points[j]
                    self.renderer.draw.line(
                        (pt1[0], pt1[1], pt2[0], pt2[1]),
                        fill=color,
                        width=line_width
                    )

            prev_color = reset_color
            while self.keep_running:
                with self.renderer.lock:
                    # Only generate one new pulse at a time; trailing "reset_color" pulse
                    # erases the most recent pulse.
                    if not pulses or (
                        prev_color == pulse_color and pulses[-1][0] == 10):
                        # Create a new pulse
                        if prev_color == pulse_color:
                            pulses.append([0, reset_color])
                        else:
                            pulses.append([0, pulse_color])
                        prev_color = pulses[-1][1]

                    for pulse_num, pulse in enumerate(pulses):
                        i = pulse[0]
                        color = pulse[1]
                        if i < len(self.inputs[0]) - 1:
                            # We're in the input curves
                            draw_line_segment(self.inputs, i, i+1, color)
                        elif i < len(self.inputs[0]) + len(center_bar_pts) - 2:
                            # We're in the center bar
                            index = i - len(self.inputs[0]) + 1
                            draw_line_segment([center_bar_pts], index, index+1, color)
                        elif i < len(self.inputs[0]) + len(center_bar_pts) - 2 + len(self.outputs[0]) - 1:
                            index = i - (len(self.inputs[0]) + len(center_bar_pts) - 2)
                            draw_line_segment(self.outputs, index, index+1, color)
                        else:
                            # This pulse is done
                            del pulses[pulse_num]
                            continue

                        pulse[0] += 1

                    self.renderer.show_image()

                # No need to CPU limit when running in its own thread?
                time.sleep(0.02)



@dataclass
class PSBTMathScreen(ButtonListScreen):
    input_amount: int = 0
    num_inputs: int = 0
    spend_amount: int = 0
    num_recipients: int = 0
    fee_amount: int = 0
    change_amount: int = 0
    burn_amount: int = 0
    is_high_fee_tx: bool = False


    def __post_init__(self):
        # Customize defaults
        self.title = _("Transaction Math")
        self.button_data = [ButtonOption("Review recipients")]
        self.is_bottom_list = True

        super().__post_init__()

        # Only show the "burned" line when something was burned (most OP_RETURNs carry no
        # value). Decided before the amount is reformatted into a string below.
        has_burned_amount = self.burn_amount > 0

        if self.input_amount > 1e6:
            denomination = _("btc")
            self.input_amount /= 1e8
            self.spend_amount /= 1e8
            self.change_amount /= 1e8
            self.burn_amount /= 1e8
            self.input_amount = f"{self.input_amount:,.8f}"
            self.spend_amount = f"{self.spend_amount:,.8f}"
            self.change_amount = f"{self.change_amount:,.8f}"
            self.burn_amount = f"{self.burn_amount:,.8f}"

            # Note: We keep the fee denominated in sats; just left pad it so it still
            # lines up properly.
            self.fee_amount = f"{self.fee_amount:10}"
        else:
            denomination = _("sats")
            self.input_amount = f"{self.input_amount:,}"
            self.spend_amount = f"{self.spend_amount:,}"
            self.fee_amount = f"{self.fee_amount:,}"
            self.change_amount = f"{self.change_amount:,}"
            self.burn_amount = f"{self.burn_amount:,}"

        longest_amount = max(len(self.input_amount), len(self.spend_amount), len(self.fee_amount), len(self.change_amount), len(self.burn_amount))
        if len(self.input_amount) < longest_amount:
            self.input_amount = " " * (longest_amount - len(self.input_amount)) + self.input_amount

        if len(self.spend_amount) < longest_amount:
            self.spend_amount = " " * (longest_amount - len(self.spend_amount)) + self.spend_amount

        if len(self.fee_amount) < longest_amount:
            self.fee_amount = " " * (longest_amount - len(self.fee_amount)) + self.fee_amount

        if len(self.change_amount) < longest_amount:
            self.change_amount = " " * (longest_amount - len(self.change_amount)) + self.change_amount

        if len(self.burn_amount) < longest_amount:
            self.burn_amount = " " * (longest_amount - len(self.burn_amount)) + self.burn_amount

        # Render the info to temp Image
        # TODO: Test rendering the numeric amounts without the supersampling
        body_width = self.canvas_width - 2*GUIConstants.EDGE_PADDING
        body_height = self.buttons[0].screen_y - self.top_nav.height - 2*GUIConstants.COMPONENT_PADDING
        ssf = 2  # Super-sampling factor
        image = Image.new("RGB", (body_width*ssf, body_height*ssf))
        draw = ImageDraw.Draw(image)

        body_font = Fonts.get_font(GUIConstants.get_body_font_name(), (GUIConstants.get_body_font_size())*ssf)
        fixed_width_font = Fonts.get_font(GUIConstants.FIXED_WIDTH_FONT_NAME, (GUIConstants.get_body_font_size() + 6)*ssf)
        left, top, right, bottom  = fixed_width_font.getbbox(self.input_amount + "+")
        digits_width, digits_height = right - left, bottom - top

        # Draw each line of the equation
        cur_y = 0

        def render_amount(cur_y, amount_str, info_text, info_text_color=GUIConstants.BODY_FONT_COLOR):
            secondary_digit_color = "#888"
            tertiary_digit_color = "#666"
            digit_group_spacing = 2 * ssf
            # secondary_digit_color = GUIConstants.BODY_FONT_COLOR
            # tertiary_digit_color = GUIConstants.BODY_FONT_COLOR
            # digit_group_spacing = 0
            if denomination == _('btc'):
                display_str = amount_str
                main_zone = display_str[:-6]
                mid_zone = display_str[-6:-3]
                end_zone = display_str[-3:]
                left, top, right, bottom  = fixed_width_font.getbbox(main_zone)
                main_zone_width, th = right - left, bottom - top
                left, top, right, bottom  = fixed_width_font.getbbox(end_zone)
                mid_zone_width, th = right - left, bottom - top
                draw.text((0, cur_y), text=main_zone, font=fixed_width_font, fill=GUIConstants.BODY_FONT_COLOR)
                draw.text((main_zone_width + digit_group_spacing, cur_y), text=mid_zone, font=fixed_width_font, fill=secondary_digit_color)
                draw.text((main_zone_width + digit_group_spacing + mid_zone_width + digit_group_spacing, cur_y), text=end_zone, font=fixed_width_font, fill=tertiary_digit_color)
            else:
                draw.text((0, cur_y), text=amount_str, font=fixed_width_font, fill=GUIConstants.BODY_FONT_COLOR)
            draw.text((digits_width + 3*digit_group_spacing, cur_y), text=info_text, font=body_font, fill=info_text_color)

        render_amount(
            cur_y,
            f" {self.input_amount}",
            info_text=ngettext("input", "inputs", self.num_inputs),
        )

        # spend_amount will be zero on self-transfers; only display when there's an
        # external recipient.
        if self.num_recipients > 0:
            cur_y += digits_height + GUIConstants.BODY_LINE_SPACING * ssf
            render_amount(
                cur_y,
                f"-{self.spend_amount}",
                info_text=ngettext("recipient", "recipients", self.num_recipients),
            )

        # Burned sats get their own line so the numbers on screen add up to the inputs
        if has_burned_amount:
            cur_y += digits_height + GUIConstants.BODY_LINE_SPACING * ssf
            render_amount(
                cur_y,
                f"-{self.burn_amount}",
                # TRANSLATOR_NOTE: Sats destroyed by an OP_RETURN output; sits alongside "recipients", "fee", and "change" in the transaction's arithmetic
                info_text=_("burned") + PSBTOverviewScreen.WARNING_MARK,
                info_text_color=GUIConstants.DIRE_WARNING_COLOR,
            )

        cur_y += digits_height + GUIConstants.BODY_LINE_SPACING * ssf

        info_text = _("fee")
        info_text_color = GUIConstants.BODY_FONT_COLOR
        if self.is_high_fee_tx:
            info_text += PSBTOverviewScreen.WARNING_MARK
            info_text_color = GUIConstants.DIRE_WARNING_COLOR
        render_amount(
            cur_y,
            f"-{self.fee_amount}",
            info_text=info_text,
            info_text_color=info_text_color,
        )

        cur_y += digits_height + GUIConstants.BODY_LINE_SPACING * ssf
        draw.line((0, cur_y, image.width, cur_y), fill=GUIConstants.BODY_FONT_COLOR, width=1)
        cur_y += GUIConstants.BODY_LINE_SPACING * ssf

        render_amount(
            cur_y,
            f" {self.change_amount}",
            # TRANSLATOR_NOTE: Denonination is inserted (e.g. your "btc change" or "sats change")
            info_text=_("{} change").format(denomination),
            info_text_color="darkorange"  # super-sampling alters the perceived color
        )

        # Resize to target and sharpen final image
        image = image.resize((body_width, body_height), Image.Resampling.LANCZOS)
        self.paste_images.append((image.filter(ImageFilter.SHARPEN), (GUIConstants.EDGE_PADDING, self.top_nav.height + GUIConstants.COMPONENT_PADDING)))



@dataclass
class PSBTAddressDetailsScreen(ButtonListScreen):
    address: str = None
    amount: int = 0

    def __post_init__(self):
        # Customize defaults
        self.is_bottom_list = True

        super().__post_init__()

        center_img_height = self.buttons[0].screen_y - self.top_nav.height

        # Figuring out how to vertically center the sats and the address is
        # difficult so we just render to a temp image and paste it in place.
        center_img = Image.new("RGB", (self.canvas_width, center_img_height), GUIConstants.BACKGROUND_COLOR)
        draw = ImageDraw.Draw(center_img)

        btc_amount = BtcAmount(
            image_draw=draw,
            canvas=center_img,
            total_sats=self.amount,
            screen_y=int(GUIConstants.COMPONENT_PADDING/2),
        )

        formatted_address = FormattedAddress(
            image_draw=draw,
            canvas=center_img,
            width=self.canvas_width - 2*GUIConstants.EDGE_PADDING,
            screen_x=GUIConstants.EDGE_PADDING,
            screen_y=btc_amount.height + GUIConstants.COMPONENT_PADDING,
            font_size=24,
            address=self.address,
        )

        # Render each to the temp img we passed in
        btc_amount.render()
        formatted_address.render()

        self.body_img = center_img.crop((
            0,
            0,
            self.canvas_width,
            formatted_address.screen_y + formatted_address.height
        ))
        body_img_y = self.top_nav.height + int((center_img_height - self.body_img.height - GUIConstants.COMPONENT_PADDING)/2)

        self.paste_images.append((self.body_img, (0, body_img_y)))



@dataclass
class PSBTChangeDetailsScreen(ButtonListScreen):
    # How the screen marks the change address
    RENDER_CHANGE_AS__UNDECORATED = 0
    RENDER_CHANGE_AS__WARNING = 1
    RENDER_CHANGE_AS__VERIFIED = 2

    amount: int = 0
    address: str = None
    is_multisig: bool = False
    fingerprint: str = None
    derivation_path: str = None
    is_change_derivation_path: bool = True
    derivation_path_addr_index: int = 0
    render_change_as: int = RENDER_CHANGE_AS__UNDECORATED
    is_address_index_beyond_window: bool = False

    def __post_init__(self):
        # Customize defaults
        self.is_bottom_list = True
        super().__post_init__()

        self.components.append(BtcAmount(
            total_sats=self.amount,
            screen_y=self.top_nav.height + GUIConstants.COMPONENT_PADDING,
        ))

        screen_y = self.components[-1].screen_y + self.components[-1].height + GUIConstants.COMPONENT_PADDING

        if self.is_change_derivation_path :
            # TRANSLATOR_NOTE: Describes the address type (change or receive)
            addr_type = _("change address")
        else: 
            addr_type = _("receive address")

        # TRANSLATOR_NOTE: Symbol for index number, e.g. "address #3"
        index_num_symbol = _("#")

        # note: NOT marking this for translation, hoping that the var ordering will not
        # need to change in other languages.
        value_text = f"{addr_type} {index_num_symbol}{self.derivation_path_addr_index}"
        index_font_color = GUIConstants.LABEL_FONT_COLOR
        address_font_color = GUIConstants.ACCENT_COLOR
        if self.render_change_as == self.RENDER_CHANGE_AS__WARNING:
            # Add "(?)" to the index line and give it the warning color. The address
            # fades to gray, so that the warning stands out.
            value_text += " (?)"
            index_font_color = GUIConstants.DIRE_WARNING_COLOR
            address_font_color = GUIConstants.LABEL_FONT_COLOR

        self.components.append(TextArea(
            text=value_text,
            font_color=index_font_color,
            font_size=GUIConstants.LABEL_FONT_SIZE,
            is_text_centered=True,
            screen_x=GUIConstants.EDGE_PADDING,
            screen_y=screen_y,
        ))

        self.components.append(FormattedAddress(
            screen_y=self.components[-1].screen_y + self.components[-1].height,
            address=self.address,
            max_lines=1,
            font_accent_color=address_font_color,
        ))

        # Each status line below the address is an icon and a short message
        status_lines = []
        if self.render_change_as == self.RENDER_CHANGE_AS__VERIFIED:
            status_lines.append(dict(
                icon_name=SeedSignerIconConstants.SUCCESS,
                icon_color=GUIConstants.SUCCESS_COLOR,
                value_text=_("Address verified!"),
            ))

        if self.is_address_index_beyond_window:
            status_lines.append(dict(
                icon_name=SeedSignerIconConstants.WARNING,
                icon_color=GUIConstants.WARNING_COLOR,
                # TRANSLATOR_NOTE: Variable is an address index such as "#20000". Calls out that this address is far beyond the addresses being spent.
                value_text=_("Distant index {}").format(f"{index_num_symbol}{self.derivation_path_addr_index}"),
            ))

        if len(status_lines) == 1:
            # How much empty space is left between the bottom of the addr and the first button?
            status_line_top = self.components[-1].screen_y + self.components[-1].height
            available_y = self.buttons[0].screen_y - status_line_top

            self.components.append(IconTextLine(
                **status_lines[0],
                is_text_centered=True,
                screen_x=GUIConstants.EDGE_PADDING,
                screen_y=status_line_top,
                height=available_y,  # Let the component auto-center vertically
            ))

        elif len(status_lines) > 1:
            # Space the lines by what is actually drawn, so the visible gaps above,
            # between, and below them are equal. The address's characters run past the
            # bottom of its box, and each line's icon rises above the top of its own box.
            address = self.components[-1]
            address_bottom = address.screen_y
            for ((text_x, text_y), text, font_color, font) in address.text_params:
                address_bottom = max(address_bottom, address.screen_y + text_y + font.getbbox(text)[3])

            sample_line = IconTextLine(**status_lines[0])
            icon_offset = sample_line.icon.screen_y - sample_line.screen_y
            icon_height = sample_line.icon.height
            gap = int((self.buttons[0].screen_y - address_bottom - len(status_lines) * icon_height) / (len(status_lines) + 1))

            icon_y = address_bottom + gap
            for status_line in status_lines:
                self.components.append(IconTextLine(
                    **status_line,
                    is_text_centered=True,
                    screen_x=GUIConstants.EDGE_PADDING,
                    screen_y=icon_y - icon_offset,
                ))
                icon_y += icon_height + gap



@dataclass
class PSBTOpReturnScreen(ButtonListScreen):
    op_return_data: bytes = None
    burn_amount: int = 0

    def __post_init__(self):
        # Customize defaults
        self.is_bottom_list = True

        super().__post_init__()

        # TODO: Page through a payload too big for one screen instead of cutting it. That
        # needs a paged Screen that measures each page against the screen size.
        # 80 is the old relay limit, so any OP_RETURN that used to be standard fits.
        max_length = 80
        lines = []
        try:
            # Decide on the whole payload before cutting it, so the cut can't split a
            # multi-byte character
            text = self.op_return_data.decode(errors="strict")[:max_length]  # "strict" is a good enough heuristic to decide if it's human readable
            num_bytes_not_shown = len(self.op_return_data) - len(text.encode())
            is_hex = False
        except UnicodeDecodeError:
            # Contains data that can't be converted to UTF-8; probably encoded and not
            # meant to be human readable.
            # TRANSLATOR_NOTE: Shown when displaying OP_RETURN as non-human-readable hexadecimal data
            lines.append((_("raw hex data"), GUIConstants.LABEL_FONT_COLOR))

            # Hex fills the screen from the top, 12 bytes to a line on a 240px wide
            # screen, so each line above it after "raw hex data" costs it 12 bytes
            if self.burn_amount > 0:
                max_length -= 12
            if len(self.op_return_data) > max_length:
                max_length -= 12
            text = self.op_return_data[:max_length].hex()
            num_bytes_not_shown = max(len(self.op_return_data) - max_length, 0)
            is_hex = True

        if num_bytes_not_shown:
            # Without this line, a cut-short payload would look just like a complete one
            # TRANSLATOR_NOTE: How much of an OP_RETURN payload too large to show all of could not be displayed (e.g. "3,456 bytes not shown"). Keep it short: it must fit on one line.
            lines.append((_("{} bytes not shown").format(f"{num_bytes_not_shown:,}"), GUIConstants.WARNING_COLOR))

        if self.burn_amount > 0:
            # TRANSLATOR_NOTE: An OP_RETURN output destroys any sats sent to it (e.g. "burns 10,000 sats"). Keep it short: it must fit on one line.
            lines.append((_("burns {} sats").format(f"{self.burn_amount:,}"), GUIConstants.DIRE_WARNING_COLOR))

        screen_y = self.top_nav.height
        for line, font_color in lines:
            self.components.append(TextArea(
                text=line,
                font_color=font_color,
                font_size=GUIConstants.LABEL_FONT_SIZE,
                screen_y=screen_y,
                # Measure to the baseline so the lines are evenly spaced, whichever
                # letters they have
                height_ignores_below_baseline=True,
            ))
            screen_y += self.components[-1].height + GUIConstants.BODY_LINE_SPACING

        if not lines:
            screen_y += GUIConstants.COMPONENT_PADDING

        if not self.op_return_data:
            # Say so rather than leave a blank screen that looks like a rendering bug
            self.components.append(TextArea(
                # TRANSLATOR_NOTE: Shown in place of an OP_RETURN payload when the output carries no data
                text=_("(no data)"),
                font_color=GUIConstants.LABEL_FONT_COLOR,
                screen_y=screen_y,
                height=self.buttons[0].screen_y - screen_y - GUIConstants.COMPONENT_PADDING,
            ))
            return

        if not is_hex:
            # Simple case: display human-readable text
            self.components.append(TextArea(
                text=text,
                font_size=GUIConstants.get_top_nav_title_font_size(),
                is_text_centered=True,
                screen_y=screen_y,
                height=self.buttons[0].screen_y - screen_y - GUIConstants.COMPONENT_PADDING,
            ))
            return

        # Not readable text, so show it as hex
        font = Fonts.get_font(GUIConstants.FIXED_WIDTH_FONT_NAME, size=GUIConstants.get_body_font_size())
        (left, top, right, bottom) = font.getbbox("X", anchor="ls")
        chars_per_line = int((self.canvas_width - 2*GUIConstants.EDGE_PADDING) / (right - left))
        num_lines = math.ceil(len(text) / chars_per_line)
        hex_text = ""
        for i in range(num_lines):
            hex_text += (text[i*chars_per_line:(i+1)*chars_per_line]) + "\n"
        hex_text = hex_text[:-1]

        self.components.append(TextArea(
            text=hex_text,
            font_name=GUIConstants.FIXED_WIDTH_FONT_NAME,
            font_size=GUIConstants.get_body_font_size(),
            screen_y=screen_y,
        ))



@dataclass
class PSBTFinalizeScreen(ButtonListScreen):
    def __post_init__(self):
        # Customize defaults
        self.title = _("Sign Transaction")
        self.is_bottom_list = True
        super().__post_init__()

        icon = Icon(
            icon_name=SeedSignerIconConstants.SIGN,
            icon_color=GUIConstants.INFO_COLOR,
            icon_size=GUIConstants.ICON_LARGE_BUTTON_SIZE,
            screen_y=self.top_nav.height + GUIConstants.COMPONENT_PADDING
        )
        icon.screen_x = int((self.canvas_width - icon.width)/2)
        self.components.append(icon)

        self.components.append(TextArea(
            text=_("Click to approve this transaction"),
            screen_y=icon.screen_y + icon.height + 2*GUIConstants.COMPONENT_PADDING
        ))
